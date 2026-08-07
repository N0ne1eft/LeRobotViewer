"""FastAPI application for the read-only local viewer."""

from __future__ import annotations

import asyncio
import hashlib
import math
import mimetypes
import re
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import orjson
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.gzip import GZipMiddleware

from . import __version__
from .api_models import (
    ConfigResponse,
    DatasetItem,
    DatasetListResponse,
    DebugEventResponse,
    DebugEventTimelineResponse,
    EpisodeItem,
    EpisodePageResponse,
    HealthResponse,
    ManifestResponse,
    MediaItem,
    ProxyRequest,
    ProxyResponse,
    StateDimensionResponse,
    StateFeatureResponse,
    StateTimelineResponse,
)
from .datasets import DatasetAdapter, DatasetRegistry
from .domain import (
    DatasetError,
    DatasetNotFoundError,
    DatasetSummary,
    EpisodeNotFoundError,
    EpisodeSummary,
    InvalidDatasetError,
    InvalidPaginationError,
    PathOutsideRootError,
)
from .domain import (
    MediaSource as DatasetMediaSource,
)
from .media import (
    ByteRangeError,
    ExternalLRUCache,
    FFmpegImageTranscoder,
    FFmpegTranscoder,
    FFprobeCache,
    FFprobeError,
    H264ProxyManager,
    MediaError,
    MediaSource,
    ParquetImageProxyManager,
    ProxyJob,
    ProxyStatus,
    UnsafeMediaPath,
    prepare_file_slice,
)
from .settings import Settings


def _opaque_id(value: str, *, size: int = 12) -> str:
    return hashlib.blake2s(value.encode("utf-8"), digest_size=size).hexdigest()


def _media_id(feature_key: str) -> str:
    return _opaque_id(feature_key, size=10)


_UNSAFE_DATASET_PATH_DETAIL = "Path is outside the configured dataset root"
_UNSAFE_MEDIA_PATH_DETAIL = "Media path is not safely contained by the configured root"
_HIGH_BIT_DEPTH_PIXEL_FORMAT = re.compile(
    r"(?:p(?:9|10|12|14|16)(?:le|be)?$|^(?:gray|ya)(?:9|10|12|14|16)|"
    r"^p0(?:10|12|16)|^(?:rgb|bgr)48|^(?:rgba|bgra|argb|abgr)64|"
    r"^(?:xyz12|grayf32|gbrp(?:a)?f32))"
)


class StateByteCache:
    """Small, thread-safe LRU of already serialized episode timelines."""

    def __init__(self, max_bytes: int = 256 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._items: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[str, int]) -> bytes | None:
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key: tuple[str, int], value: bytes) -> None:
        if len(value) > self.max_bytes:
            return
        with self._lock:
            previous = self._items.pop(key, None)
            if previous is not None:
                self._size -= len(previous)
            self._items[key] = value
            self._size += len(value)
            while self._size > self.max_bytes and self._items:
                _, removed = self._items.popitem(last=False)
                self._size -= len(removed)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._size = 0


class ViewerRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings.validated()
        self.registry = DatasetRegistry(self.settings.root)
        self.probes = FFprobeCache()
        assert self.settings.cache_dir is not None
        cache = ExternalLRUCache(
            self.settings.cache_dir,
            max_bytes=int(self.settings.cache_size_gb * 1024**3),
        )
        cache.ensure_external_to(self.settings.root)
        transcoder = FFmpegTranscoder(encoder=self.settings.encoder)
        self.proxies = H264ProxyManager(cache, probe_cache=self.probes, transcoder=transcoder)
        image_transcoder = FFmpegImageTranscoder(encoder=self.settings.encoder)
        self.image_proxies = ParquetImageProxyManager(
            cache, transcoder=image_transcoder
        )
        self.state_cache = StateByteCache()
        self._public_to_internal: dict[str, str] = {}
        self._summaries: tuple[DatasetSummary, ...] = ()
        self._mapping_lock = threading.RLock()
        self.rescan()

    def rescan(self) -> tuple[DatasetSummary, ...]:
        summaries = self.registry.rescan()
        mapping: dict[str, str] = {}
        for summary in summaries:
            public_id = _opaque_id(summary.relative_path)
            existing = mapping.get(public_id)
            if existing is not None and existing != summary.relative_path:
                raise RuntimeError("Unexpected dataset ID collision")
            mapping[public_id] = summary.relative_path
        with self._mapping_lock:
            self._summaries = summaries
            self._public_to_internal = mapping
        self.state_cache.clear()
        return summaries

    def summaries(self) -> tuple[DatasetSummary, ...]:
        with self._mapping_lock:
            return self._summaries

    def public_id(self, internal_id: str) -> str:
        return _opaque_id(internal_id)

    def adapter(self, public_id: str) -> DatasetAdapter:
        with self._mapping_lock:
            internal = self._public_to_internal.get(public_id)
        if internal is None:
            self.rescan()
            with self._mapping_lock:
                internal = self._public_to_internal.get(public_id)
        if internal is None:
            raise DatasetNotFoundError(f"Unknown dataset ID: {public_id}")
        return self.registry.open(internal)

    def proxy_job(self, job_id: str) -> ProxyJob | None:
        return self.proxies.get(job_id) or self.image_proxies.get(job_id)


def _redact_runtime_paths(runtime: ViewerRuntime, detail: str) -> str:
    """Remove canonical host paths before returning diagnostics to a browser."""

    replacements = [(runtime.settings.root, "<dataset-root>")]
    if runtime.settings.cache_dir is not None:
        replacements.append((runtime.settings.cache_dir, "<cache-dir>"))
    redacted = detail
    for path, label in replacements:
        redacted = redacted.replace(str(path), label)
    return redacted


def _public_dataset_error_detail(runtime: ViewerRuntime, exc: DatasetError) -> str:
    if isinstance(exc, PathOutsideRootError):
        return _UNSAFE_DATASET_PATH_DETAIL
    return _redact_runtime_paths(runtime, str(exc))


def _public_media_error_detail(runtime: ViewerRuntime, exc: MediaError) -> str:
    if isinstance(exc, UnsafeMediaPath) or getattr(exc, "error_code", None) == "unsafe_media_path":
        return _UNSAFE_MEDIA_PATH_DETAIL
    return _redact_runtime_paths(runtime, str(exc))


def _dataset_item(runtime: ViewerRuntime, summary: DatasetSummary) -> DatasetItem:
    warnings = [warning.message for warning in summary.warnings]
    return DatasetItem(
        id=runtime.public_id(summary.id),
        name=summary.name,
        relative_path=summary.relative_path,
        codebase_version=summary.codebase_version,
        format=summary.format.value,
        robot_type=summary.robot_type,
        fps=summary.fps,
        total_episodes=summary.total_episodes,
        total_frames=summary.total_frames,
        camera_count=len(summary.video_features),
        state_feature_count=len(summary.state_features),
        status="partial" if warnings else "ready",
        warnings=warnings,
    )


def _episode_item(item: EpisodeSummary) -> EpisodeItem:
    return EpisodeItem(
        id=str(item.episode_index),
        episode_index=item.episode_index,
        label=f"Episode {item.episode_index}",
        length=item.length,
        duration=item.duration_seconds,
        tasks=list(item.tasks),
    )


def _episode_page(
    adapter: DatasetAdapter, *, offset: int, limit: int, search: str | None
) -> EpisodePageResponse:
    query = (search or "").strip().casefold()
    if not query:
        page = adapter.episodes(offset=offset, limit=limit)
        return EpisodePageResponse(
            items=[_episode_item(item) for item in page.items],
            offset=page.offset,
            limit=page.limit,
            total=page.total,
        )

    # Adapters already materialize and cache their normalized episode metadata.
    # Iterate through their public pagination API to keep the server independent
    # of the V2 JSONL and V3 Parquet representations.
    matches: list[EpisodeSummary] = []
    cursor = 0
    total = adapter.summary.total_episodes
    while cursor < total:
        page = adapter.episodes(offset=cursor, limit=min(1000, total - cursor))
        if not page.items:
            break
        for item in page.items:
            haystack = " ".join((str(item.episode_index), *item.tasks)).casefold()
            if query in haystack:
                matches.append(item)
        cursor += len(page.items)
        total = page.total
    selected = matches[offset : offset + limit]
    return EpisodePageResponse(
        items=[_episode_item(item) for item in selected],
        offset=offset,
        limit=limit,
        total=len(matches),
    )


def _resolve_dataset_media(
    adapter: DatasetAdapter, episode_index: int, media_id: str
) -> tuple[DatasetMediaSource, Any]:
    manifest = adapter.manifest(episode_index)
    features = {feature.key: feature for feature in adapter.features}
    for source in manifest.media:
        if _media_id(source.feature_key) == media_id:
            return source, features.get(source.feature_key)
    raise DatasetNotFoundError(f"Unknown media ID {media_id!r} for episode {episode_index}")


def _mime_type(path: Path, container: str | None) -> str:
    if container == "mp4":
        return "video/mp4"
    if container == "webm":
        return "video/webm"
    if container == "avi":
        return "video/x-msvideo"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _is_high_bit_depth_pixel_format(pixel_format: str | None) -> bool:
    if not pixel_format:
        return False
    return _HIGH_BIT_DEPTH_PIXEL_FORMAT.search(pixel_format.strip().casefold()) is not None


def _bounded_episode_media_duration(
    source: DatasetMediaSource,
    *,
    fps: float,
    frame_count: int,
) -> float:
    """Cap a metadata segment to the normalized episode frame duration."""

    episode_duration = max(0.0, frame_count / fps)
    start = source.start_time_seconds
    end = source.end_time_seconds
    if (
        end is not None
        and math.isfinite(start)
        and math.isfinite(end)
        and end > start
    ):
        return min(episode_duration, end - start)
    return episode_duration


async def _media_item(
    runtime: ViewerRuntime,
    public_dataset_id: str,
    episode_index: int,
    source: DatasetMediaSource,
    feature: Any,
    fps: float,
    frame_count: int,
) -> tuple[MediaItem, str | None]:
    media_id = _media_id(source.feature_key)
    label = source.feature_key.removeprefix("observation.images.")
    is_image = getattr(getattr(feature, "kind", None), "value", None) == "image"
    is_depth = bool(getattr(getattr(feature, "video", None), "is_depth_map", False))
    pixel_format = getattr(getattr(feature, "video", None), "pixel_format", None)
    display_only = is_depth or _is_high_bit_depth_pixel_format(pixel_format)
    duration = _bounded_episode_media_duration(
        source,
        fps=fps,
        frame_count=frame_count,
    )
    if not source.available:
        return (
            MediaItem(
                id=media_id,
                feature_key=source.feature_key,
                label=label,
                media_url=None,
                mime_type="application/octet-stream",
                fps=fps,
                frame_count=frame_count,
                source_offset=source.start_time_seconds,
                source_end=source.end_time_seconds,
                duration=duration,
                status="missing",
                error=source.warning.message if source.warning else "Media file is missing",
                requires_proxy=False,
                display_only=display_only,
                kind="image_sequence" if is_image else "video",
            ),
            source.warning.message if source.warning else "Media file is missing",
        )

    try:
        verified = MediaSource.from_path(runtime.settings.root, source.path)
    except UnsafeMediaPath:
        detail = _UNSAFE_MEDIA_PATH_DETAIL
        return (
            MediaItem(
                id=media_id,
                feature_key=source.feature_key,
                label=label,
                media_url=None,
                mime_type="application/octet-stream",
                fps=fps,
                frame_count=frame_count,
                source_offset=source.start_time_seconds,
                source_end=source.end_time_seconds,
                duration=duration,
                status="error",
                error=detail,
                display_only=display_only,
                kind="image_sequence" if is_image else "video",
            ),
            detail,
        )

    codec = source.codec
    width = getattr(getattr(feature, "video", None), "width", None)
    height = getattr(getattr(feature, "video", None), "height", None)
    warning: str | None = None
    if not is_image and source.container != "parquet":
        try:
            probe = await runtime.probes.probe(verified)
            codec = probe.codec_name
            width = probe.width or width
            height = probe.height or height
            pixel_format = probe.pixel_format or pixel_format
        except FFprobeError as exc:
            warning = _redact_runtime_paths(
                runtime, f"Could not probe {source.feature_key}: {exc}"
            )

    high_bit_depth = _is_high_bit_depth_pixel_format(pixel_format)
    display_only = is_depth or high_bit_depth
    inherently_unsupported = is_image or high_bit_depth or (codec or "").casefold() in {
        "ffv1",
        "rawvideo",
        "prores",
    }
    inherently_unsupported = inherently_unsupported or source.container in {"avi", "parquet"}
    requires_proxy = runtime.settings.transcode == "always" or inherently_unsupported
    status: Literal["ready", "missing", "unsupported", "error"] = "ready"
    error = None
    if requires_proxy and runtime.settings.transcode == "never":
        status = "unsupported"
        error = "This camera requires a browser-compatible proxy, but transcoding is disabled"

    encoded_dataset = quote(public_dataset_id, safe="")
    media_url = (
        None
        if is_image
        else f"/api/v1/datasets/{encoded_dataset}/episodes/{episode_index}/media/{media_id}"
    )
    return (
        MediaItem(
            id=media_id,
            feature_key=source.feature_key,
            label=label,
            media_url=media_url,
            mime_type=_mime_type(source.path, source.container),
            codec=codec,
            width=width,
            height=height,
            fps=fps,
            # ffprobe describes the complete source file. In V3 that file can
            # contain many episodes, so its nb_frames is never the camera's
            # episode-local frame count exposed to the playback controller.
            frame_count=frame_count,
            source_offset=source.start_time_seconds,
            source_end=source.end_time_seconds,
            duration=max(0.0, duration),
            status=status,
            error=error,
            requires_proxy=requires_proxy,
            display_only=display_only,
            kind="image_sequence" if is_image else "video",
        ),
        warning or error,
    )


def _proxy_response(runtime: ViewerRuntime, job: ProxyJob) -> ProxyResponse:
    snapshot = job.snapshot()
    ready = snapshot.status == ProxyStatus.READY
    error = snapshot.error
    if error is not None:
        if snapshot.error_code == "unsafe_media_path":
            error = _UNSAFE_MEDIA_PATH_DETAIL
        else:
            error = _redact_runtime_paths(runtime, error)
    return ProxyResponse(
        id=job.cache_key,
        status=snapshot.status.value,
        progress=1.0 if ready else float(snapshot.fraction or 0.0),
        url=f"/api/v1/proxies/{job.cache_key}/media" if ready else None,
        error=error,
        encoder=snapshot.encoder,
    )


def _file_response(asset: Any, request: Request) -> Response:
    try:
        file_slice = prepare_file_slice(asset, request.headers.get("range"))
    except ByteRangeError as exc:
        return Response(status_code=416, headers=exc.headers)
    # Prevent the application JSON gzip middleware from changing byte offsets
    # or Content-Length for seekable media responses.
    file_slice.headers["Content-Encoding"] = "identity"
    etag_matches = request.headers.get("if-none-match") == file_slice.headers.get("ETag")
    if etag_matches and not request.headers.get("range"):
        headers = {
            key: value
            for key, value in file_slice.headers.items()
            if key != "Content-Length"
        }
        return Response(status_code=304, headers=headers)
    if request.method == "HEAD":
        return Response(status_code=file_slice.status_code, headers=file_slice.headers)
    return StreamingResponse(
        file_slice.iter_bytes(),
        status_code=file_slice.status_code,
        headers=file_slice.headers,
        media_type=file_slice.media_type,
    )


def create_app(settings: Settings) -> FastAPI:
    runtime = ViewerRuntime(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await asyncio.gather(runtime.proxies.close(), runtime.image_proxies.close())

    app = FastAPI(
        title="LeRobot Viewer API",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.viewer = runtime
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if not request.url.path.startswith("/api/"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "font-src 'self' data:; img-src 'self' data: blob:; media-src 'self' blob:; "
                "connect-src 'self'",
            )
        return response

    @app.exception_handler(DatasetError)
    async def dataset_error_handler(request: Request, exc: DatasetError) -> Response:
        if isinstance(exc, (DatasetNotFoundError, EpisodeNotFoundError)):
            status = 404
        elif isinstance(exc, InvalidPaginationError):
            status = 422
        elif isinstance(exc, (PathOutsideRootError, InvalidDatasetError)):
            status = 400
        else:
            status = 500
        return JSONResponse(
            status_code=status,
            content={"detail": _public_dataset_error_detail(runtime, exc)},
        )

    @app.exception_handler(MediaError)
    async def media_error_handler(request: Request, exc: MediaError) -> Response:
        status = 400 if isinstance(exc, UnsafeMediaPath) else 500
        return JSONResponse(
            status_code=status,
            content={"detail": _public_media_error_detail(runtime, exc)},
        )

    @app.get("/api/v1/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse()

    @app.get("/api/v1/config", response_model=ConfigResponse)
    async def config() -> ConfigResponse:
        return ConfigResponse(
            root_name=runtime.settings.root.name or str(runtime.settings.root),
            transcode=runtime.settings.transcode,
            encoder=runtime.settings.encoder,
            version=__version__,
        )

    @app.get("/api/v1/datasets", response_model=DatasetListResponse)
    async def datasets() -> DatasetListResponse:
        return DatasetListResponse(
            datasets=[_dataset_item(runtime, summary) for summary in runtime.summaries()]
        )

    @app.post("/api/v1/datasets/rescan", response_model=DatasetListResponse)
    async def rescan() -> DatasetListResponse:
        summaries = await asyncio.to_thread(runtime.rescan)
        return DatasetListResponse(datasets=[_dataset_item(runtime, item) for item in summaries])

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes", response_model=EpisodePageResponse
    )
    async def episodes(
        dataset_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
        search: str | None = Query(None, max_length=200),
    ) -> EpisodePageResponse:
        adapter = runtime.adapter(dataset_id)
        return await asyncio.to_thread(
            _episode_page, adapter, offset=offset, limit=limit, search=search
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/manifest",
        response_model=ManifestResponse,
    )
    async def manifest(dataset_id: str, episode_index: int) -> ManifestResponse:
        adapter = runtime.adapter(dataset_id)
        normalized = await asyncio.to_thread(adapter.manifest, episode_index)
        feature_map = {feature.key: feature for feature in adapter.features}
        described = await asyncio.gather(
            *(
                _media_item(
                    runtime,
                    dataset_id,
                    episode_index,
                    source,
                    feature_map.get(source.feature_key),
                    normalized.fps,
                    normalized.episode.length,
                )
                for source in normalized.media
            )
        )
        cameras = [item for item, _warning in described]
        warnings = [
            _redact_runtime_paths(runtime, warning.message)
            for warning in normalized.warnings
        ]
        warnings.extend(warning for _item, warning in described if warning)
        return ManifestResponse(
            dataset_id=dataset_id,
            episode_id=str(episode_index),
            episode_index=episode_index,
            fps=normalized.fps,
            frame_count=normalized.episode.length,
            duration=normalized.episode.duration_seconds,
            tasks=list(normalized.episode.tasks),
            cameras=cameras,
            warnings=list(dict.fromkeys(warnings)),
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/state",
        response_model=StateTimelineResponse,
    )
    async def state(dataset_id: str, episode_index: int) -> Response:
        key = (dataset_id, episode_index)
        cached = runtime.state_cache.get(key)
        if cached is not None:
            return Response(cached, media_type="application/json")
        adapter = runtime.adapter(dataset_id)
        timeline = await asyncio.to_thread(adapter.state_timeline, episode_index)
        payload = StateTimelineResponse(
            timestamps=list(timeline.timestamps),
            frame_indices=list(timeline.frame_indices),
            features=[
                StateFeatureResponse(
                    key=feature.feature_key,
                    label=feature.feature_key.removeprefix("observation.state."),
                    dimensions=[
                        StateDimensionResponse(name=dimension.name, values=list(dimension.values))
                        for dimension in feature.dimensions
                    ],
                )
                for feature in timeline.features
            ],
            warnings=[
                _redact_runtime_paths(runtime, warning.message)
                for warning in timeline.warnings
            ],
        )
        encoded = orjson.dumps(payload.model_dump(mode="json"))
        runtime.state_cache.put(key, encoded)
        return Response(encoded, media_type="application/json")

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/events",
        response_model=DebugEventTimelineResponse,
    )
    async def debug_events(
        dataset_id: str, episode_index: int
    ) -> DebugEventTimelineResponse:
        adapter = runtime.adapter(dataset_id)
        timeline = await asyncio.to_thread(adapter.debug_events, episode_index)
        return DebugEventTimelineResponse(
            episode_index=timeline.episode_index,
            episode_length=timeline.episode_length,
            events=[
                DebugEventResponse(
                    event=event.event,
                    frame_index=event.frame_index,
                    time=event.frame_index / adapter.fps,
                    timestamp_ns=(
                        str(event.timestamp_ns) if event.timestamp_ns is not None else None
                    ),
                    relative_timestamp=event.relative_timestamp_seconds,
                )
                for event in timeline.events
            ],
            warnings=[
                _redact_runtime_paths(runtime, warning.message)
                for warning in timeline.warnings
            ],
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/actions",
        response_model=StateTimelineResponse,
    )
    async def actions(dataset_id: str, episode_index: int) -> StateTimelineResponse:
        adapter = runtime.adapter(dataset_id)
        timeline = await asyncio.to_thread(adapter.action_timeline, episode_index)
        return StateTimelineResponse(
            timestamps=list(timeline.timestamps),
            frame_indices=list(timeline.frame_indices),
            features=[
                StateFeatureResponse(
                    key=feature.feature_key,
                    label=feature.feature_key,
                    dimensions=[
                        StateDimensionResponse(name=dimension.name, values=list(dimension.values))
                        for dimension in feature.dimensions
                    ],
                )
                for feature in timeline.features
            ],
            warnings=[
                _redact_runtime_paths(runtime, warning.message)
                for warning in timeline.warnings
            ],
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/teleoperation",
        response_model=StateTimelineResponse,
    )
    async def teleoperation(dataset_id: str, episode_index: int) -> StateTimelineResponse:
        adapter = runtime.adapter(dataset_id)
        timeline = await asyncio.to_thread(adapter.teleoperation_timeline, episode_index)
        return StateTimelineResponse(
            timestamps=list(timeline.timestamps),
            frame_indices=list(timeline.frame_indices),
            features=[
                StateFeatureResponse(
                    key=feature.feature_key,
                    label=feature.feature_key,
                    dimensions=[
                        StateDimensionResponse(name=dimension.name, values=list(dimension.values))
                        for dimension in feature.dimensions
                    ],
                )
                for feature in timeline.features
            ],
            warnings=[
                _redact_runtime_paths(runtime, warning.message)
                for warning in timeline.warnings
            ],
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/extra-features",
        response_model=StateTimelineResponse,
    )
    async def extra_features(dataset_id: str, episode_index: int) -> StateTimelineResponse:
        adapter = runtime.adapter(dataset_id)
        timeline = await asyncio.to_thread(adapter.extra_feature_timeline, episode_index)
        return StateTimelineResponse(
            timestamps=list(timeline.timestamps),
            frame_indices=list(timeline.frame_indices),
            features=[
                StateFeatureResponse(
                    key=feature.feature_key,
                    label=feature.feature_key,
                    dimensions=[
                        StateDimensionResponse(name=dimension.name, values=list(dimension.values))
                        for dimension in feature.dimensions
                    ],
                )
                for feature in timeline.features
            ],
            warnings=[
                _redact_runtime_paths(runtime, warning.message)
                for warning in timeline.warnings
            ],
        )

    @app.get(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/media/{media_id}",
        operation_id="get_source_media",
    )
    @app.head(
        "/api/v1/datasets/{dataset_id}/episodes/{episode_index}/media/{media_id}",
        include_in_schema=False,
    )
    async def source_media(
        dataset_id: str, episode_index: int, media_id: str, request: Request
    ) -> Response:
        adapter = runtime.adapter(dataset_id)
        source, feature = await asyncio.to_thread(
            _resolve_dataset_media, adapter, episode_index, media_id
        )
        if not source.available:
            raise HTTPException(status_code=404, detail="Media file is missing")
        if getattr(getattr(feature, "kind", None), "value", None) == "image":
            raise HTTPException(status_code=415, detail="Image sequences require a proxy")
        verified = MediaSource.from_path(runtime.settings.root, source.path)
        return _file_response(verified, request)

    @app.post("/api/v1/proxies", response_model=ProxyResponse)
    async def start_proxy(body: ProxyRequest, response: Response) -> ProxyResponse:
        if runtime.settings.transcode == "never":
            raise HTTPException(status_code=409, detail="Proxy transcoding is disabled")
        try:
            episode_index = int(body.episode_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid episode ID") from exc
        adapter = runtime.adapter(body.dataset_id)
        source, feature = await asyncio.to_thread(
            _resolve_dataset_media, adapter, episode_index, body.media_id
        )
        if not source.available:
            raise HTTPException(status_code=404, detail="Media file is missing")
        is_image = getattr(getattr(feature, "kind", None), "value", None) == "image"
        if is_image:
            job = await runtime.image_proxies.request(
                MediaSource.from_path(runtime.settings.root, source.path),
                feature_key=source.feature_key,
                episode_index=episode_index,
                fps=adapter.fps,
                image_root=adapter.dataset_path,
            )
        else:
            verified = MediaSource.from_path(runtime.settings.root, source.path)
            episode = adapter.episode(episode_index)
            duration = _bounded_episode_media_duration(
                source,
                fps=adapter.fps,
                frame_count=episode.length,
            )
            if duration <= 0 or episode.length <= 0:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot create a video proxy for an empty episode",
                )
            start_seconds = source.start_time_seconds
            if not math.isfinite(start_seconds) or start_seconds < 0:
                start_seconds = 0.0
            job = await runtime.proxies.request(
                verified,
                start_seconds=start_seconds,
                duration_seconds=duration,
                max_frames=episode.length,
            )
        result = _proxy_response(runtime, job)
        response.status_code = 200 if result.status == "ready" else 202
        return result

    @app.get("/api/v1/proxies/{job_id}", response_model=ProxyResponse)
    async def proxy_status(job_id: str) -> ProxyResponse:
        job = runtime.proxy_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Unknown proxy job")
        return _proxy_response(runtime, job)

    @app.get("/api/v1/proxies/{job_id}/media", operation_id="get_proxy_media")
    @app.head("/api/v1/proxies/{job_id}/media", include_in_schema=False)
    async def proxy_media(job_id: str, request: Request) -> Response:
        job = runtime.proxy_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Unknown proxy job")
        if not job.done:
            raise HTTPException(status_code=409, detail="Proxy is not ready")
        try:
            record = await job.wait()
        except MediaError as exc:
            raise HTTPException(
                status_code=500,
                detail=_public_media_error_detail(runtime, exc),
            ) from exc
        return _file_response(record, request)

    static_root = Path(__file__).with_name("static")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        index = static_root / "index.html"
        candidate = (static_root / path).resolve(strict=False)
        try:
            candidate.relative_to(static_root.resolve(strict=True))
        except (OSError, ValueError):
            raise HTTPException(status_code=404) from None
        if path and candidate.is_file():
            return FileResponse(candidate)
        if index.is_file():
            return FileResponse(index)
        return HTMLResponse(
            "<h1>LeRobot Viewer frontend is not built</h1>"
            "<p>Run <code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code>.</p>",
            status_code=503,
        )

    return app
