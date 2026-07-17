"""Read-only media inspection, byte serving, and browser proxy generation.

The module deliberately has no FastAPI/Starlette dependency.  A server endpoint
can pass :class:`FileSlice.iter_bytes` to ``StreamingResponse`` and use its
``status_code`` and ``headers`` verbatim.

Source files are never written.  Transcoded files are committed atomically to a
separate, size-bounded cache supplied by the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import math
import mimetypes
import os
import re
import stat as stat_module
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from email.utils import formatdate
from enum import Enum
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any, Literal, cast

DEFAULT_STREAM_CHUNK_SIZE = 1024 * 1024
_CACHE_KEY_RE = re.compile(r"^[0-9a-f]{64}$")


class MediaError(RuntimeError):
    """Base class for media subsystem failures."""


class UnsafeMediaPath(MediaError):
    """Raised when a path escapes its configured root or is not a regular file."""

    error_code = "unsafe_media_path"


class ByteRangeError(MediaError):
    """Raised for a malformed or unsatisfiable HTTP Range header."""

    def __init__(self, message: str, total_size: int) -> None:
        super().__init__(message)
        self.total_size = total_size

    @property
    def headers(self) -> dict[str, str]:
        """Headers suitable for an HTTP 416 response."""

        return {"Accept-Ranges": "bytes", "Content-Range": f"bytes */{self.total_size}"}


class FFprobeError(MediaError):
    """Raised when ffprobe cannot inspect a video."""


class FFmpegEncodeError(MediaError):
    """Raised when an ffmpeg encoding attempt fails."""

    def __init__(self, encoder: str, detail: str) -> None:
        super().__init__(f"ffmpeg encoder {encoder!r} failed: {detail}")
        self.encoder = encoder
        self.detail = detail


class ProxyJobError(MediaError):
    """Raised by :meth:`ProxyJob.wait` when proxy generation failed."""

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


class ImageSequenceError(MediaError):
    """Base class for Parquet-backed image sequence failures."""

    error_code = "image_sequence_error"


class ImageSequenceDependencyError(ImageSequenceError):
    """Raised when optional PyArrow or Pillow support is unavailable."""

    error_code = "image_sequence_dependency_missing"


class UnsupportedImageCell(ImageSequenceError):
    """Raised for a Parquet image representation the viewer cannot decode."""

    error_code = "unsupported_image_cell"


@dataclass(frozen=True, slots=True)
class SourceFingerprint:
    """Identity used to invalidate probe and proxy cache entries safely."""

    path: str
    device: int
    inode: int
    size: int
    mtime_ns: int

    def as_dict(self) -> dict[str, int | str]:
        return {
            "path": self.path,
            "device": self.device,
            "inode": self.inode,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
        }


@dataclass(frozen=True, slots=True)
class MediaSource:
    """A verified regular file contained by a canonical read-only root."""

    root: Path
    path: Path
    relative_path: Path
    asset_id: str

    @classmethod
    def from_path(cls, root: Path | str, candidate: Path | str) -> MediaSource:
        """Resolve *candidate* beneath *root*, rejecting traversal and symlink escape.

        ``candidate`` may be root-relative or absolute.  The launch root itself
        may be a symlink; it is canonicalized before containment is checked.
        """

        try:
            canonical_root = Path(root).expanduser().resolve(strict=True)
        except OSError as exc:
            raise UnsafeMediaPath(f"media root is not accessible: {root}") from exc
        if not canonical_root.is_dir():
            raise UnsafeMediaPath(f"media root is not a directory: {canonical_root}")

        raw_candidate = Path(candidate).expanduser()
        joined = raw_candidate if raw_candidate.is_absolute() else canonical_root / raw_candidate
        try:
            canonical_path = joined.resolve(strict=True)
            relative_path = canonical_path.relative_to(canonical_root)
            file_stat = canonical_path.stat()
        except (OSError, ValueError) as exc:
            raise UnsafeMediaPath(
                f"media path escapes root or does not exist: {candidate}"
            ) from exc
        if not stat_module.S_ISREG(file_stat.st_mode):
            raise UnsafeMediaPath(f"media path is not a regular file: {canonical_path}")

        digest = hashlib.sha256(relative_path.as_posix().encode("utf-8")).hexdigest()
        return cls(canonical_root, canonical_path, relative_path, digest)

    def fingerprint(self) -> SourceFingerprint:
        """Restat the source, so replacement or mutation invalidates cached work."""

        try:
            canonical_path = self.path.resolve(strict=True)
            canonical_path.relative_to(self.root)
            file_stat = canonical_path.stat()
        except (OSError, ValueError) as exc:
            raise UnsafeMediaPath(f"source is no longer safely contained: {self.path}") from exc
        if canonical_path != self.path or not stat_module.S_ISREG(file_stat.st_mode):
            raise UnsafeMediaPath(f"source is no longer the verified regular file: {self.path}")
        return SourceFingerprint(
            path=str(canonical_path),
            device=file_stat.st_dev,
            inode=file_stat.st_ino,
            size=file_stat.st_size,
            mtime_ns=file_stat.st_mtime_ns,
        )


@dataclass(frozen=True, slots=True)
class MediaProbe:
    """Browser-relevant metadata for the first video stream."""

    codec_name: str
    codec_tag: str | None
    profile: str | None
    pixel_format: str | None
    width: int | None
    height: int | None
    duration_seconds: float | None
    frame_rate: float | None
    frame_count: int | None

    @property
    def mime_codec(self) -> str | None:
        """Return a conservative MP4 codec token for browser capability checks."""

        tag = (self.codec_tag or "").strip().lower()
        if tag and tag not in {"[0][0][0][0]", "0x0000"}:
            return tag
        return {
            "h264": "avc1",
            "hevc": "hvc1",
            "h265": "hvc1",
            "av1": "av01",
            "vp9": "vp09",
        }.get(self.codec_name.lower())


class FFprobeCache:
    """Asynchronous, fingerprint-keyed ffprobe cache with in-flight deduplication."""

    def __init__(
        self,
        ffprobe_binary: str = "ffprobe",
        *,
        max_entries: int = 512,
        timeout_seconds: float = 20.0,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.ffprobe_binary = ffprobe_binary
        self.max_entries = max_entries
        self.timeout_seconds = timeout_seconds
        self._cache: OrderedDict[SourceFingerprint, MediaProbe] = OrderedDict()
        self._inflight: dict[SourceFingerprint, asyncio.Task[MediaProbe]] = {}
        self._lock = asyncio.Lock()

    async def probe(self, source: MediaSource) -> MediaProbe:
        fingerprint = source.fingerprint()
        async with self._lock:
            cached = self._cache.get(fingerprint)
            if cached is not None:
                self._cache.move_to_end(fingerprint)
                return cached
            task = self._inflight.get(fingerprint)
            if task is None:
                task = asyncio.create_task(self._probe_uncached(source.path))
                self._inflight[fingerprint] = task

        # One cancelled request must not cancel inspection shared by other requests.
        try:
            result = await asyncio.shield(task)
        except BaseException:
            if task.done():
                async with self._lock:
                    if self._inflight.get(fingerprint) is task:
                        self._inflight.pop(fingerprint, None)
            raise

        async with self._lock:
            if self._inflight.get(fingerprint) is task:
                self._inflight.pop(fingerprint, None)
            self._cache[fingerprint] = result
            self._cache.move_to_end(fingerprint)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
        return result

    async def _probe_uncached(self, path: Path) -> MediaProbe:
        command = (
            self.ffprobe_binary,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        )
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise FFprobeError(f"could not start ffprobe: {exc}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=self.timeout_seconds
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.communicate()
            raise FFprobeError(f"ffprobe timed out for {path}") from exc
        if process.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            raise FFprobeError(f"ffprobe failed for {path}: {detail}")
        try:
            payload = json.loads(stdout)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FFprobeError(f"ffprobe returned invalid JSON for {path}") from exc
        return _parse_ffprobe_payload(payload, path)


def _parse_ffprobe_payload(payload: Any, path: Path) -> MediaProbe:
    if not isinstance(payload, dict):
        raise FFprobeError(f"ffprobe returned a non-object for {path}")
    streams = payload.get("streams")
    if not isinstance(streams, list) or not streams or not isinstance(streams[0], dict):
        raise FFprobeError(f"no video stream found in {path}")
    stream = cast(dict[str, Any], streams[0])
    raw_format_info = payload.get("format")
    format_info = (
        cast(dict[str, Any], raw_format_info) if isinstance(raw_format_info, dict) else {}
    )
    codec_name = stream.get("codec_name")
    if not isinstance(codec_name, str) or not codec_name:
        raise FFprobeError(f"video stream has no codec name in {path}")

    duration = _optional_positive_float(stream.get("duration"))
    if duration is None:
        duration = _optional_positive_float(format_info.get("duration"))
    frame_rate = _parse_fraction(stream.get("avg_frame_rate"))
    if frame_rate is None:
        frame_rate = _parse_fraction(stream.get("r_frame_rate"))

    return MediaProbe(
        codec_name=codec_name,
        codec_tag=_optional_string(stream.get("codec_tag_string")),
        profile=_optional_string(stream.get("profile")),
        pixel_format=_optional_string(stream.get("pix_fmt")),
        width=_optional_int(stream.get("width")),
        height=_optional_int(stream.get("height")),
        duration_seconds=duration,
        frame_rate=frame_rate,
        frame_count=_optional_int(stream.get("nb_frames")),
    )


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _optional_positive_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def _parse_fraction(value: Any) -> float | None:
    if not isinstance(value, str) or not value or value in {"0/0", "N/A"}:
        return None
    try:
        parsed = float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


@dataclass(frozen=True, slots=True)
class ByteRange:
    """An inclusive byte interval within a representation."""

    start: int
    end: int
    total_size: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    @property
    def content_range(self) -> str:
        return f"bytes {self.start}-{self.end}/{self.total_size}"


def parse_byte_range(header: str | None, total_size: int) -> ByteRange | None:
    """Parse one RFC 9110 byte range.

    Multiple ranges are rejected because the viewer intentionally does not
    generate multipart responses.  End positions beyond EOF are clamped.
    """

    if total_size < 0:
        raise ValueError("total_size cannot be negative")
    if header is None or not header.strip():
        return None
    value = header.strip()
    if not value.lower().startswith("bytes="):
        raise ByteRangeError("only byte ranges are supported", total_size)
    specification = value[6:].strip()
    if "," in specification:
        raise ByteRangeError("multiple ranges are not supported", total_size)
    if specification.count("-") != 1:
        raise ByteRangeError("malformed byte range", total_size)
    first, last = (part.strip() for part in specification.split("-", 1))
    if not first and not last:
        raise ByteRangeError("empty byte range", total_size)
    if total_size == 0:
        raise ByteRangeError("range is unsatisfiable for an empty file", total_size)

    if not first:
        if not last.isdecimal():
            raise ByteRangeError("malformed suffix byte range", total_size)
        suffix_length = int(last)
        if suffix_length <= 0:
            raise ByteRangeError("suffix byte range must be positive", total_size)
        start = max(0, total_size - suffix_length)
        return ByteRange(start, total_size - 1, total_size)

    if not first.isdecimal() or (last and not last.isdecimal()):
        raise ByteRangeError("malformed byte range", total_size)
    start = int(first)
    if start >= total_size:
        raise ByteRangeError("range starts beyond end of file", total_size)
    end = total_size - 1 if not last else min(int(last), total_size - 1)
    if end < start:
        raise ByteRangeError("range end precedes range start", total_size)
    return ByteRange(start, end, total_size)


@dataclass(frozen=True, slots=True)
class FileSlice:
    """A framework-neutral description of a full or ranged file response."""

    path: Path
    start: int
    end: int
    total_size: int
    status_code: int
    headers: dict[str, str]
    media_type: str
    chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE

    @property
    def length(self) -> int:
        return max(0, self.end - self.start + 1)

    def iter_bytes(self) -> Iterator[bytes]:
        """Yield exactly this slice; suitable for Starlette ``StreamingResponse``."""

        remaining = self.length
        if remaining == 0:
            return
        with self.path.open("rb") as file:
            file.seek(self.start)
            while remaining:
                chunk = file.read(min(self.chunk_size, remaining))
                if not chunk:
                    raise MediaError(f"media file was truncated while streaming: {self.path}")
                remaining -= len(chunk)
                yield chunk


def prepare_file_slice(
    asset: MediaSource | ProxyRecord | Path | str,
    range_header: str | None,
    *,
    media_type: str | None = None,
    chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE,
) -> FileSlice:
    """Build status, headers, and body iterator data for a media response."""

    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    path = _asset_path(asset)
    try:
        file_stat = path.stat()
    except OSError as exc:
        raise UnsafeMediaPath(f"media file is not accessible: {path}") from exc
    if not stat_module.S_ISREG(file_stat.st_mode):
        raise UnsafeMediaPath(f"media path is not a regular file: {path}")

    parsed_range = parse_byte_range(range_header, file_stat.st_size)
    if parsed_range is None:
        start = 0
        end = file_stat.st_size - 1
        status_code = 200
    else:
        start = parsed_range.start
        end = parsed_range.end
        status_code = 206

    resolved_type = media_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    length = max(0, end - start + 1)
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Type": resolved_type,
        "ETag": f'"{file_stat.st_mtime_ns:x}-{file_stat.st_size:x}"',
        "Last-Modified": formatdate(file_stat.st_mtime, usegmt=True),
    }
    if parsed_range is not None:
        headers["Content-Range"] = parsed_range.content_range
    return FileSlice(
        path=path,
        start=start,
        end=end,
        total_size=file_stat.st_size,
        status_code=status_code,
        headers=headers,
        media_type=resolved_type,
        chunk_size=chunk_size,
    )


def _asset_path(asset: MediaSource | ProxyRecord | Path | str) -> Path:
    if isinstance(asset, MediaSource):
        asset.fingerprint()
        return asset.path
    if isinstance(asset, ProxyRecord):
        return asset.verified_path()
    return Path(asset)


class ExternalLRUCache:
    """Atomic MP4 cache that never writes beneath an associated dataset root.

    Access updates the cached file's mtime, which is used as the LRU clock.
    The byte bound is soft only for a single protected entry larger than the
    configured capacity; older entries are still evicted in that case.
    """

    def __init__(self, root: Path | str, *, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        cache_root = Path(root).expanduser()
        cache_root.mkdir(parents=True, exist_ok=True)
        self.root = cache_root.resolve(strict=True)
        if not self.root.is_dir():
            raise UnsafeMediaPath(f"cache root is not a directory: {self.root}")
        self.max_bytes = max_bytes

    def ensure_external_to(self, dataset_root: Path | str) -> None:
        canonical_dataset = Path(dataset_root).expanduser().resolve(strict=True)
        if _contains(canonical_dataset, self.root) or _contains(self.root, canonical_dataset):
            raise UnsafeMediaPath(
                f"proxy cache {self.root} must not overlap dataset root {canonical_dataset}"
            )

    def path_for(self, key: str) -> Path:
        self._validate_key(key)
        return self.root / f"{key}.mp4"

    def new_temp_path(self, key: str) -> Path:
        self._validate_key(key)
        return self.root / f".{key}.{uuid.uuid4().hex}.tmp.mp4"

    def lookup(self, key: str) -> Path | None:
        path = self.path_for(key)
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            return None
        if not stat_module.S_ISREG(file_stat.st_mode) or file_stat.st_size <= 0:
            return None
        os.utime(path, None)
        return path

    def commit(self, key: str, temp_path: Path | str) -> Path:
        """Atomically publish a completed temp file and enforce the LRU budget."""

        final_path = self.path_for(key)
        candidate = Path(temp_path)
        try:
            canonical_parent = candidate.parent.resolve(strict=True)
            candidate_stat = candidate.lstat()
        except OSError as exc:
            raise MediaError(f"proxy temp file is not accessible: {candidate}") from exc
        if canonical_parent != self.root or not stat_module.S_ISREG(candidate_stat.st_mode):
            raise UnsafeMediaPath(f"proxy temp file is outside cache root: {candidate}")
        if candidate_stat.st_size <= 0:
            raise MediaError("refusing to cache an empty proxy")
        os.replace(candidate, final_path)
        os.utime(final_path, None)
        self.evict(protected={final_path})
        return final_path

    def evict(self, *, protected: set[Path] | None = None) -> list[Path]:
        protected_resolved = {path.resolve() for path in protected or set()}
        entries: list[tuple[int, int, Path]] = []
        total_size = 0
        for path in self.root.glob("*.mp4"):
            if _CACHE_KEY_RE.fullmatch(path.stem) is None:
                continue
            try:
                file_stat = path.lstat()
            except FileNotFoundError:
                continue
            if not stat_module.S_ISREG(file_stat.st_mode):
                continue
            total_size += file_stat.st_size
            entries.append((file_stat.st_mtime_ns, file_stat.st_size, path))
        entries.sort(key=lambda item: (item[0], item[2].name))

        removed: list[Path] = []
        for _, size, path in entries:
            if total_size <= self.max_bytes:
                break
            if path.resolve() in protected_resolved:
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            total_size -= size
            removed.append(path)
        return removed

    @staticmethod
    def _validate_key(key: str) -> None:
        if _CACHE_KEY_RE.fullmatch(key) is None:
            raise ValueError("cache keys must be lowercase SHA-256 hex digests")


def _contains(parent: Path, child: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


ProgressCallback = Callable[[float, float | None, str, str | None], Awaitable[None] | None]


class FFmpegTranscoder:
    """Create seek-friendly H.264 MP4 proxies with NVENC-to-libx264 fallback."""

    def __init__(
        self,
        ffmpeg_binary: str = "ffmpeg",
        *,
        prefer_nvenc: bool | None = None,
        encoder: Literal["auto", "h264_nvenc", "libx264"] = "auto",
        timeout_seconds: float | None = None,
    ) -> None:
        if encoder not in {"auto", "h264_nvenc", "libx264"}:
            raise ValueError(f"unsupported H.264 encoder mode: {encoder!r}")
        if prefer_nvenc is not None:
            if encoder != "auto":
                raise ValueError("prefer_nvenc and an explicit encoder cannot be combined")
            encoder = "auto" if prefer_nvenc else "libx264"
        self.ffmpeg_binary = ffmpeg_binary
        self.encoder_mode = encoder
        # Retained as a compatibility/readability attribute for callers that
        # only need to know whether NVENC can be considered at all.
        self.prefer_nvenc = encoder != "libx264"
        self.timeout_seconds = timeout_seconds
        self._nvenc_supported: bool | None = None
        self._nvenc_lock = asyncio.Lock()

    async def transcode(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        max_frames: int | None = None,
        progress: ProgressCallback,
    ) -> str:
        _validate_clip(start_seconds, duration_seconds)
        _validate_max_frames(max_frames)
        encoders = await self._encoder_candidates()

        errors: list[str] = []
        for encoder in encoders:
            output_path.unlink(missing_ok=True)
            await _call_progress(progress, 0.0, 0.0 if duration_seconds else None, encoder, None)
            try:
                if max_frames is None:
                    # Keep existing subclasses/callers source compatible when
                    # they do not opt into the episode frame ceiling.
                    await self._encode_attempt(
                        source,
                        output_path,
                        start_seconds=start_seconds,
                        duration_seconds=duration_seconds,
                        encoder=encoder,
                        progress=progress,
                    )
                else:
                    await self._encode_attempt(
                        source,
                        output_path,
                        start_seconds=start_seconds,
                        duration_seconds=duration_seconds,
                        max_frames=max_frames,
                        encoder=encoder,
                        progress=progress,
                    )
            except FFmpegEncodeError as exc:
                errors.append(str(exc))
                output_path.unlink(missing_ok=True)
                if encoder == "h264_nvenc" and "libx264" in encoders:
                    await _call_progress(
                        progress,
                        0.0,
                        0.0 if duration_seconds else None,
                        "libx264",
                        "NVENC failed; retrying with libx264",
                    )
                    continue
                raise
            return encoder
        raise FFmpegEncodeError("h264", "; ".join(errors))

    async def _encoder_candidates(self) -> tuple[str, ...]:
        """Return attempts for the configured mode.

        ``auto`` probes NVENC and falls back to CPU if either discovery or the
        actual encode fails. An explicit ``h264_nvenc`` request is deliberately
        not converted into auto mode: it makes one NVENC attempt and reports a
        failure when the requested encoder/GPU is unavailable.
        """

        if self.encoder_mode == "libx264":
            return ("libx264",)
        if self.encoder_mode == "h264_nvenc":
            return ("h264_nvenc",)
        if await self._supports_nvenc():
            return ("h264_nvenc", "libx264")
        return ("libx264",)

    async def _supports_nvenc(self) -> bool:
        if self._nvenc_supported is not None:
            return self._nvenc_supported
        async with self._nvenc_lock:
            if self._nvenc_supported is not None:
                return self._nvenc_supported
            try:
                process = await asyncio.create_subprocess_exec(
                    self.ffmpeg_binary,
                    "-hide_banner",
                    "-encoders",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await process.communicate()
            except OSError:
                self._nvenc_supported = False
            else:
                self._nvenc_supported = process.returncode == 0 and b"h264_nvenc" in stdout
            return self._nvenc_supported

    async def _encode_attempt(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        max_frames: int | None = None,
        encoder: str,
        progress: ProgressCallback,
    ) -> None:
        command = [
            self.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
        ]
        if start_seconds > 0:
            command.extend(("-ss", _format_seconds(start_seconds)))
        command.extend(("-i", str(source.path)))
        if duration_seconds is not None:
            command.extend(("-t", _format_seconds(duration_seconds)))
        command.extend(("-map", "0:v:0", "-an", "-sn", "-dn", "-c:v", encoder))
        if encoder == "h264_nvenc":
            command.extend(("-preset", "p4", "-cq", "21", "-b:v", "0"))
        else:
            command.extend(("-preset", "veryfast", "-crf", "20"))
        command.extend(
            (
                "-pix_fmt",
                "yuv420p",
                "-force_key_frames",
                "expr:gte(t,n_forced*1)",
                "-movflags",
                "+faststart",
                "-progress",
                "pipe:1",
                "-nostats",
            )
        )
        if max_frames is not None:
            command.extend(("-frames:v", str(max_frames)))
        command.append(str(output_path))

        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise FFmpegEncodeError(encoder, f"could not start ffmpeg: {exc}") from exc
        assert process.stdout is not None
        assert process.stderr is not None
        stdout_reader = process.stdout
        stderr_task = asyncio.create_task(process.stderr.read())

        async def consume_progress() -> None:
            encoded_seconds = 0.0
            while True:
                line = await stdout_reader.readline()
                if not line:
                    return
                decoded_line = line.decode("utf-8", errors="replace").strip()
                key, separator, raw_value = decoded_line.partition("=")
                if not separator:
                    continue
                parsed_time = _ffmpeg_progress_seconds(key, raw_value)
                if parsed_time is not None:
                    encoded_seconds = max(encoded_seconds, parsed_time)
                    fraction = (
                        min(1.0, encoded_seconds / duration_seconds)
                        if duration_seconds
                        else None
                    )
                    await _call_progress(progress, encoded_seconds, fraction, encoder, None)
                elif key == "progress" and raw_value == "end":
                    await _call_progress(
                        progress,
                        duration_seconds or encoded_seconds,
                        1.0,
                        encoder,
                        None,
                    )

        progress_task = asyncio.create_task(consume_progress())
        try:
            waiter: Awaitable[int] = process.wait()
            if self.timeout_seconds is not None:
                return_code = await asyncio.wait_for(waiter, timeout=self.timeout_seconds)
            else:
                return_code = await waiter
            await progress_task
            stderr = await stderr_task
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.wait()
            progress_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(progress_task, stderr_task, return_exceptions=True)
            raise FFmpegEncodeError(encoder, "encoding timed out") from exc
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            progress_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(progress_task, stderr_task, return_exceptions=True)
            raise
        if return_code != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()[-4000:]
            raise FFmpegEncodeError(encoder, detail or f"exit status {return_code}")
        try:
            output_stat = output_path.stat()
        except OSError as exc:
            raise FFmpegEncodeError(encoder, "ffmpeg produced no output file") from exc
        if output_stat.st_size <= 0:
            raise FFmpegEncodeError(encoder, "ffmpeg produced an empty output file")


def _ffmpeg_progress_seconds(key: str, value: str) -> float | None:
    try:
        if key == "out_time_us":
            return max(0.0, int(value) / 1_000_000)
        if key == "out_time_ms":
            # Despite its historical name, ffmpeg reports this field in microseconds.
            return max(0.0, int(value) / 1_000_000)
        if key == "out_time":
            hours, minutes, seconds = value.split(":", 2)
            return max(0.0, int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    except (TypeError, ValueError):
        return None
    return None


async def _call_progress(
    callback: ProgressCallback,
    encoded_seconds: float,
    fraction: float | None,
    encoder: str,
    message: str | None,
) -> None:
    result = callback(encoded_seconds, fraction, encoder, message)
    if inspect.isawaitable(result):
        await result


def _format_seconds(value: float) -> str:
    return f"{value:.9f}".rstrip("0").rstrip(".")


def _validate_clip(start_seconds: float, duration_seconds: float | None) -> None:
    if not math.isfinite(start_seconds) or start_seconds < 0:
        raise ValueError("start_seconds must be a finite non-negative number")
    if duration_seconds is not None and (
        not math.isfinite(duration_seconds) or duration_seconds <= 0
    ):
        raise ValueError("duration_seconds must be a finite positive number")


def _validate_max_frames(max_frames: int | None) -> None:
    if max_frames is None:
        return
    if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames <= 0:
        raise ValueError("max_frames must be a positive integer")


@dataclass(frozen=True, slots=True)
class _DecodedFrame:
    width: int
    height: int
    rgb: bytes


ImageFrameLoader = Callable[[int, tuple[int, int] | None], _DecodedFrame]


class FFmpegImageTranscoder(FFmpegTranscoder):
    """Pipe a restartable sequence of decoded RGB frames into an H.264 MP4."""

    async def transcode_images(
        self,
        *,
        frame_count: int,
        frame_loader: ImageFrameLoader,
        fps: float,
        output_path: Path,
        progress: ProgressCallback,
    ) -> str:
        if frame_count <= 0:
            raise ImageSequenceError("image sequence contains no frames")
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("fps must be a finite positive number")

        first_frame = frame_loader(0, None)
        if first_frame.width <= 0 or first_frame.height <= 0:
            raise UnsupportedImageCell("first image has invalid dimensions")
        expected_size = first_frame.width * first_frame.height * 3
        if len(first_frame.rgb) != expected_size:
            raise UnsupportedImageCell("first image did not decode to packed RGB24")

        encoders = await self._encoder_candidates()
        duration_seconds = frame_count / fps

        for encoder in encoders:
            output_path.unlink(missing_ok=True)
            await _call_progress(progress, 0.0, 0.0, encoder, None)
            try:
                await self._encode_images_attempt(
                    frame_count=frame_count,
                    frame_loader=frame_loader,
                    first_frame=first_frame,
                    fps=fps,
                    output_path=output_path,
                    encoder=encoder,
                    progress=progress,
                )
            except FFmpegEncodeError:
                output_path.unlink(missing_ok=True)
                if encoder == "h264_nvenc" and "libx264" in encoders:
                    await _call_progress(
                        progress,
                        0.0,
                        0.0,
                        "libx264",
                        "NVENC failed; retrying with libx264",
                    )
                    continue
                raise
            await _call_progress(progress, duration_seconds, 1.0, encoder, None)
            return encoder
        raise FFmpegEncodeError("h264", "no usable H.264 encoder")

    async def _encode_images_attempt(
        self,
        *,
        frame_count: int,
        frame_loader: ImageFrameLoader,
        first_frame: _DecodedFrame,
        fps: float,
        output_path: Path,
        encoder: str,
        progress: ProgressCallback,
    ) -> None:
        command = [
            self.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            f"{first_frame.width}x{first_frame.height}",
            "-framerate",
            _format_seconds(fps),
            "-i",
            "pipe:0",
            "-an",
            "-sn",
            "-dn",
            "-c:v",
            encoder,
        ]
        if encoder == "h264_nvenc":
            command.extend(("-preset", "p4", "-cq", "21", "-b:v", "0"))
        else:
            command.extend(("-preset", "veryfast", "-crf", "20"))
        command.extend(
            (
                "-pix_fmt",
                "yuv420p",
                "-force_key_frames",
                "expr:gte(t,n_forced*1)",
                "-movflags",
                "+faststart",
                "-frames:v",
                str(frame_count),
                str(output_path),
            )
        )

        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise FFmpegEncodeError(encoder, f"could not start ffmpeg: {exc}") from exc
        assert process.stdin is not None
        assert process.stderr is not None
        stderr_task = asyncio.create_task(process.stderr.read())
        target_size = (first_frame.width, first_frame.height)

        try:
            for index in range(frame_count):
                frame = (
                    first_frame
                    if index == 0
                    else frame_loader(index, target_size)
                )
                if (frame.width, frame.height) != target_size:
                    raise UnsupportedImageCell(
                        f"image row {index} did not normalize to {target_size[0]}x{target_size[1]}"
                    )
                if len(frame.rgb) != frame.width * frame.height * 3:
                    raise UnsupportedImageCell(f"image row {index} is not packed RGB24")
                process.stdin.write(frame.rgb)
                await process.stdin.drain()
                encoded_seconds = (index + 1) / fps
                await _call_progress(
                    progress,
                    encoded_seconds,
                    (index + 1) / frame_count,
                    encoder,
                    None,
                )
            process.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await process.stdin.wait_closed()
            waiter: Awaitable[int] = process.wait()
            if self.timeout_seconds is not None:
                return_code = await asyncio.wait_for(waiter, timeout=self.timeout_seconds)
            else:
                return_code = await waiter
            stderr = await stderr_task
        except (BrokenPipeError, ConnectionResetError) as exc:
            if process.returncode is None:
                process.kill()
            await process.wait()
            stderr = await stderr_task
            detail = stderr.decode("utf-8", errors="replace").strip()[-4000:]
            raise FFmpegEncodeError(encoder, detail or "ffmpeg closed the RGB input pipe") from exc
        except asyncio.TimeoutError as exc:
            if process.returncode is None:
                process.kill()
            await process.wait()
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise FFmpegEncodeError(encoder, "encoding timed out") from exc
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise

        if return_code != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()[-4000:]
            raise FFmpegEncodeError(encoder, detail or f"exit status {return_code}")
        try:
            output_stat = output_path.stat()
        except OSError as exc:
            raise FFmpegEncodeError(encoder, "ffmpeg produced no output file") from exc
        if output_stat.st_size <= 0:
            raise FFmpegEncodeError(encoder, "ffmpeg produced an empty output file")


def _secure_image_root(source: MediaSource, image_root: Path | str | None) -> Path:
    requested = source.root if image_root is None else Path(image_root).expanduser()
    try:
        canonical = requested.resolve(strict=True)
        canonical.relative_to(source.root)
    except (OSError, ValueError) as exc:
        raise UnsafeMediaPath(f"image root escapes dataset root: {requested}") from exc
    if not canonical.is_dir():
        raise UnsafeMediaPath(f"image root is not a directory: {canonical}")
    return canonical


def _read_parquet_image_cells(
    source: MediaSource,
    feature_key: str,
    episode_index: int,
) -> list[Any]:
    """Project one image column and, when available, the episode index column."""

    try:
        import pyarrow.compute as pc  # type: ignore[import-untyped]
        import pyarrow.parquet as pq  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ImageSequenceDependencyError(
            "PyArrow is required for Parquet-backed image playback"
        ) from exc

    if not feature_key:
        raise ImageSequenceError("feature_key cannot be empty")
    try:
        parquet = pq.ParquetFile(source.path)
        schema_names = parquet.schema_arrow.names
        if feature_key not in schema_names:
            raise ImageSequenceError(
                f"image feature {feature_key!r} is absent from the Parquet file"
            )
        columns = [feature_key]
        has_episode_index = "episode_index" in schema_names
        if has_episode_index:
            columns.append("episode_index")
        # A single projected image column is already episode-sized in V2.  Keep
        # Arrow's own worker pool disabled to avoid oversubscribing local playback.
        table = parquet.read(columns=columns, use_threads=False)
        image_column = table.column(feature_key)
        if has_episode_index:
            mask = pc.equal(table.column("episode_index"), episode_index)
            image_column = pc.filter(image_column, mask)
        cells = cast(list[Any], image_column.to_pylist())
    except ImageSequenceError:
        raise
    except Exception as exc:
        raise ImageSequenceError(f"could not read image feature {feature_key!r}: {exc}") from exc
    if not cells:
        raise ImageSequenceError(
            f"image feature {feature_key!r} has no rows for episode {episode_index}"
        )
    return cells


def _decode_image_cell(
    value: Any,
    image_root: Path,
    target_size: tuple[int, int] | None,
    *,
    row_index: int,
) -> _DecodedFrame:
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as exc:
        raise ImageSequenceDependencyError(
            "Pillow is required for Parquet-backed image playback"
        ) from exc

    if hasattr(value, "as_py"):
        value = value.as_py()
    raw_bytes: bytes | None = None
    image_path: str | None = None
    if isinstance(value, dict):
        raw = value.get("bytes")
        path_value = value.get("path")
        if isinstance(raw, (bytes, bytearray, memoryview)):
            raw_bytes = bytes(raw)
        if isinstance(path_value, (str, os.PathLike)):
            image_path = os.fspath(path_value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(value)
    elif isinstance(value, (str, os.PathLike)):
        image_path = os.fspath(value)
    else:
        raise UnsupportedImageCell(
            f"image row {row_index} must be bytes, a path, or a bytes/path mapping"
        )

    if raw_bytes is not None:
        image_input: Any = BytesIO(raw_bytes)
    elif image_path:
        image_input = MediaSource.from_path(image_root, image_path).path
    else:
        raise UnsupportedImageCell(f"image row {row_index} has neither bytes nor a path")

    try:
        with Image.open(image_input) as decoded:
            rgb = decoded.convert("RGB")
            if target_size is not None and rgb.size != target_size:
                rgb = rgb.resize(target_size, resample=Image.Resampling.BILINEAR)
            rgb.load()
            return _DecodedFrame(width=rgb.width, height=rgb.height, rgb=rgb.tobytes())
    except (OSError, UnidentifiedImageError) as exc:
        raise UnsupportedImageCell(f"could not decode image row {row_index}: {exc}") from exc


class ProxyStatus(str, Enum):
    QUEUED = "queued"
    PROBING = "probing"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProxyRecord:
    """A verified proxy output; ``path`` is internal and never user supplied."""

    cache_key: str
    path: Path
    cache_root: Path
    source_asset_id: str
    source_fingerprint: SourceFingerprint
    start_seconds: float
    duration_seconds: float | None
    encoder: str
    size: int

    def verified_path(self) -> Path:
        """Revalidate cache containment and reject a replaced symlink."""

        try:
            canonical_root = self.cache_root.resolve(strict=True)
            file_stat = self.path.lstat()
            self.path.parent.resolve(strict=True).relative_to(canonical_root)
        except (OSError, ValueError) as exc:
            raise UnsafeMediaPath(f"proxy path is no longer safely contained: {self.path}") from exc
        if not stat_module.S_ISREG(file_stat.st_mode):
            raise UnsafeMediaPath(f"proxy path is not a regular cache file: {self.path}")
        return self.path


@dataclass(frozen=True, slots=True)
class ProxyProgress:
    cache_key: str
    status: ProxyStatus
    fraction: float | None
    encoded_seconds: float
    duration_seconds: float | None
    encoder: str | None
    message: str | None
    error_code: str | None
    error: str | None


class ProxyJob:
    """Shared async result and progress stream for one proxy cache key."""

    def __init__(self, cache_key: str, duration_seconds: float | None) -> None:
        self.cache_key = cache_key
        self._status = ProxyStatus.QUEUED
        self._fraction: float | None = 0.0
        self._encoded_seconds = 0.0
        self._duration_seconds = duration_seconds
        self._encoder: str | None = None
        self._message: str | None = None
        self._error_code: str | None = None
        self._error: str | None = None
        self._record: ProxyRecord | None = None
        self._done = asyncio.Event()
        self._condition = asyncio.Condition()
        self._revision = 0
        self._task: asyncio.Task[None] | None = None

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def snapshot(self) -> ProxyProgress:
        return ProxyProgress(
            cache_key=self.cache_key,
            status=self._status,
            fraction=self._fraction,
            encoded_seconds=self._encoded_seconds,
            duration_seconds=self._duration_seconds,
            encoder=self._encoder,
            message=self._message,
            error_code=self._error_code,
            error=self._error,
        )

    async def wait(self) -> ProxyRecord:
        await self._done.wait()
        if self._record is None:
            raise ProxyJobError(
                self._error or "proxy generation failed", error_code=self._error_code
            )
        return self._record

    async def updates(self) -> AsyncIterator[ProxyProgress]:
        """Yield the latest state at each observed revision until terminal."""

        seen_revision = -1
        while True:
            async with self._condition:
                while self._revision == seen_revision:
                    await self._condition.wait()
                seen_revision = self._revision
                snapshot = self.snapshot()
            yield snapshot
            if snapshot.status in {ProxyStatus.READY, ProxyStatus.FAILED}:
                return

    async def _update(
        self,
        status: ProxyStatus,
        *,
        fraction: float | None = None,
        encoded_seconds: float | None = None,
        duration_seconds: float | None = None,
        encoder: str | None = None,
        message: str | None = None,
    ) -> None:
        async with self._condition:
            self._status = status
            if fraction is not None:
                self._fraction = min(1.0, max(0.0, fraction))
            elif status in {ProxyStatus.PROBING, ProxyStatus.RUNNING}:
                self._fraction = None
            if encoded_seconds is not None:
                self._encoded_seconds = max(0.0, encoded_seconds)
            if duration_seconds is not None:
                self._duration_seconds = duration_seconds
            if encoder is not None:
                self._encoder = encoder
            self._message = message
            self._revision += 1
            self._condition.notify_all()

    async def _succeed(self, record: ProxyRecord) -> None:
        async with self._condition:
            self._record = record
            self._status = ProxyStatus.READY
            self._fraction = 1.0
            self._encoded_seconds = record.duration_seconds or self._encoded_seconds
            self._duration_seconds = record.duration_seconds
            self._encoder = record.encoder
            self._message = None
            self._revision += 1
            self._done.set()
            self._condition.notify_all()

    async def _fail(self, error: BaseException) -> None:
        async with self._condition:
            self._status = ProxyStatus.FAILED
            self._error = str(error) or type(error).__name__
            self._error_code = getattr(error, "error_code", "proxy_generation_failed")
            self._message = None
            self._revision += 1
            self._done.set()
            self._condition.notify_all()


class H264ProxyManager:
    """Deduplicate and supervise episode-scoped H.264 proxy generation."""

    CACHE_VERSION = "h264-yuv420p-keyframes-1s-v2"

    def __init__(
        self,
        cache: ExternalLRUCache,
        *,
        probe_cache: FFprobeCache | None = None,
        transcoder: FFmpegTranscoder | None = None,
        history_limit: int = 256,
    ) -> None:
        if history_limit <= 0:
            raise ValueError("history_limit must be positive")
        self.cache = cache
        self.probe_cache = probe_cache or FFprobeCache()
        self.transcoder = transcoder or FFmpegTranscoder()
        self.history_limit = history_limit
        self._jobs: OrderedDict[str, ProxyJob] = OrderedDict()
        self._lock = asyncio.Lock()

    async def request(
        self,
        source: MediaSource,
        *,
        start_seconds: float = 0.0,
        duration_seconds: float | None = None,
        max_frames: int | None = None,
    ) -> ProxyJob:
        """Return the one shared job for a source fingerprint and clip window."""

        _validate_clip(start_seconds, duration_seconds)
        _validate_max_frames(max_frames)
        self.cache.ensure_external_to(source.root)
        fingerprint = source.fingerprint()
        cache_key = self._cache_key(
            fingerprint,
            start_seconds,
            duration_seconds,
            max_frames,
        )

        async with self._lock:
            cached_path = self.cache.lookup(cache_key)
            if cached_path is not None:
                existing = self._jobs.get(cache_key)
                if existing is not None and existing.done:
                    self._jobs.move_to_end(cache_key)
                    return existing
                record = self._record_for_cached(
                    cache_key,
                    cached_path,
                    source,
                    fingerprint,
                    start_seconds,
                    duration_seconds,
                )
                job = ProxyJob(cache_key, duration_seconds)
                await job._succeed(record)
                self._remember(cache_key, job)
                return job

            existing = self._jobs.get(cache_key)
            if existing is not None and not existing.done:
                self._jobs.move_to_end(cache_key)
                return existing
            if existing is not None:
                self._jobs.pop(cache_key, None)

            job = ProxyJob(cache_key, duration_seconds)
            self._remember(cache_key, job)
            job._task = asyncio.create_task(
                self._run_job(
                    job,
                    source,
                    fingerprint,
                    start_seconds=start_seconds,
                    duration_seconds=duration_seconds,
                    max_frames=max_frames,
                )
            )
            return job

    def get(self, cache_key: str) -> ProxyJob | None:
        return self._jobs.get(cache_key)

    async def close(self) -> None:
        """Cancel active encodes, for application shutdown."""

        tasks = [job._task for job in self._jobs.values() if job._task and not job._task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_job(
        self,
        job: ProxyJob,
        source: MediaSource,
        fingerprint: SourceFingerprint,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        max_frames: int | None,
    ) -> None:
        temp_path = self.cache.new_temp_path(job.cache_key)
        effective_duration = duration_seconds
        try:
            if effective_duration is None:
                await job._update(ProxyStatus.PROBING, fraction=None)
                probe = await self.probe_cache.probe(source)
                if probe.duration_seconds is not None:
                    if start_seconds >= probe.duration_seconds:
                        raise MediaError("proxy clip starts beyond the source duration")
                    effective_duration = probe.duration_seconds - start_seconds
                    await job._update(
                        ProxyStatus.PROBING,
                        fraction=0.0,
                        duration_seconds=effective_duration,
                    )

            async def on_progress(
                encoded_seconds: float,
                fraction: float | None,
                encoder: str,
                message: str | None,
            ) -> None:
                await job._update(
                    ProxyStatus.RUNNING,
                    fraction=fraction,
                    encoded_seconds=encoded_seconds,
                    duration_seconds=effective_duration,
                    encoder=encoder,
                    message=message,
                )

            if max_frames is None:
                encoder = await self.transcoder.transcode(
                    source,
                    temp_path,
                    start_seconds=start_seconds,
                    duration_seconds=effective_duration,
                    progress=on_progress,
                )
            else:
                encoder = await self.transcoder.transcode(
                    source,
                    temp_path,
                    start_seconds=start_seconds,
                    duration_seconds=effective_duration,
                    max_frames=max_frames,
                    progress=on_progress,
                )
            if source.fingerprint() != fingerprint:
                raise MediaError("video source changed while its proxy was generated")
            # Publishing is one rename plus a small cache-directory scan.  Keeping
            # it on this task also makes completion ordering deterministic: READY
            # is never observable before the committed path exists.
            cached_path = self.cache.commit(job.cache_key, temp_path)
            cached_stat = cached_path.stat()
            record = ProxyRecord(
                cache_key=job.cache_key,
                path=cached_path,
                cache_root=self.cache.root,
                source_asset_id=source.asset_id,
                source_fingerprint=fingerprint,
                start_seconds=start_seconds,
                duration_seconds=effective_duration,
                encoder=encoder,
                size=cached_stat.st_size,
            )
            await job._succeed(record)
        except asyncio.CancelledError as exc:
            await job._fail(exc)
            raise
        except BaseException as exc:
            await job._fail(exc)
        finally:
            temp_path.unlink(missing_ok=True)

    def _remember(self, cache_key: str, job: ProxyJob) -> None:
        self._jobs[cache_key] = job
        self._jobs.move_to_end(cache_key)
        while len(self._jobs) > self.history_limit:
            oldest_key, oldest = next(iter(self._jobs.items()))
            if not oldest.done:
                break
            self._jobs.pop(oldest_key, None)

    @classmethod
    def _cache_key(
        cls,
        fingerprint: SourceFingerprint,
        start_seconds: float,
        duration_seconds: float | None,
        max_frames: int | None,
    ) -> str:
        payload = {
            "source": fingerprint.as_dict(),
            "start_seconds": start_seconds,
            "duration_seconds": duration_seconds,
            "max_frames": max_frames,
            "cache_version": cls.CACHE_VERSION,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _record_for_cached(
        self,
        cache_key: str,
        path: Path,
        source: MediaSource,
        fingerprint: SourceFingerprint,
        start_seconds: float,
        duration_seconds: float | None,
    ) -> ProxyRecord:
        file_stat = path.stat()
        return ProxyRecord(
            cache_key=cache_key,
            path=path,
            cache_root=self.cache.root,
            source_asset_id=source.asset_id,
            source_fingerprint=fingerprint,
            start_seconds=start_seconds,
            duration_seconds=duration_seconds,
            encoder="cached",
            size=file_stat.st_size,
        )


class ParquetImageProxyManager:
    """Build H.264 proxies from image columns stored in a Parquet episode.

    Only ``feature_key`` and, when present, ``episode_index`` are projected from
    Parquet.  Image cells may be encoded bytes, root-contained paths, or the
    standard ``{"bytes": ..., "path": ...}`` image mapping.
    """

    CACHE_VERSION = "parquet-images-rgb24-h264-v1"

    def __init__(
        self,
        cache: ExternalLRUCache,
        *,
        transcoder: FFmpegImageTranscoder | None = None,
        history_limit: int = 256,
    ) -> None:
        if history_limit <= 0:
            raise ValueError("history_limit must be positive")
        self.cache = cache
        self.transcoder = transcoder or FFmpegImageTranscoder()
        self.history_limit = history_limit
        self._jobs: OrderedDict[str, ProxyJob] = OrderedDict()
        self._lock = asyncio.Lock()

    async def request(
        self,
        parquet_source: MediaSource,
        *,
        feature_key: str,
        episode_index: int,
        fps: float,
        image_root: Path | str | None = None,
    ) -> ProxyJob:
        """Return a deduplicated proxy job for one Parquet image feature."""

        if isinstance(episode_index, bool) or not isinstance(episode_index, int):
            raise TypeError("episode_index must be an integer")
        if episode_index < 0:
            raise ValueError("episode_index cannot be negative")
        if not feature_key:
            raise ValueError("feature_key cannot be empty")
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("fps must be a finite positive number")

        self.cache.ensure_external_to(parquet_source.root)
        canonical_image_root = _secure_image_root(parquet_source, image_root)
        fingerprint = parquet_source.fingerprint()
        cache_key = self._cache_key(
            fingerprint,
            feature_key=feature_key,
            episode_index=episode_index,
            fps=fps,
            image_root=canonical_image_root,
        )

        async with self._lock:
            cached_path = self.cache.lookup(cache_key)
            if cached_path is not None:
                existing = self._jobs.get(cache_key)
                if existing is not None and existing.done:
                    self._jobs.move_to_end(cache_key)
                    return existing
                file_stat = cached_path.stat()
                record = ProxyRecord(
                    cache_key=cache_key,
                    path=cached_path,
                    cache_root=self.cache.root,
                    source_asset_id=parquet_source.asset_id,
                    source_fingerprint=fingerprint,
                    start_seconds=0.0,
                    duration_seconds=None,
                    encoder="cached",
                    size=file_stat.st_size,
                )
                job = ProxyJob(cache_key, None)
                await job._succeed(record)
                self._remember(cache_key, job)
                return job

            existing = self._jobs.get(cache_key)
            if existing is not None and not existing.done:
                self._jobs.move_to_end(cache_key)
                return existing
            if existing is not None:
                self._jobs.pop(cache_key, None)

            job = ProxyJob(cache_key, None)
            self._remember(cache_key, job)
            job._task = asyncio.create_task(
                self._run_job(
                    job,
                    parquet_source,
                    fingerprint,
                    feature_key=feature_key,
                    episode_index=episode_index,
                    fps=fps,
                    image_root=canonical_image_root,
                )
            )
            return job

    def get(self, cache_key: str) -> ProxyJob | None:
        return self._jobs.get(cache_key)

    async def close(self) -> None:
        tasks = [job._task for job in self._jobs.values() if job._task and not job._task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_job(
        self,
        job: ProxyJob,
        parquet_source: MediaSource,
        fingerprint: SourceFingerprint,
        *,
        feature_key: str,
        episode_index: int,
        fps: float,
        image_root: Path,
    ) -> None:
        temp_path = self.cache.new_temp_path(job.cache_key)
        try:
            await job._update(
                ProxyStatus.PROBING,
                fraction=None,
                message="Reading image column",
            )
            # Arrow column projection and Pillow decoding are native operations;
            # keep them in this supervised background task.  The frame pipe
            # yields to the event loop on every ffmpeg drain/progress update.
            cells = _read_parquet_image_cells(parquet_source, feature_key, episode_index)
            duration_seconds = len(cells) / fps
            await job._update(
                ProxyStatus.PROBING,
                fraction=0.0,
                duration_seconds=duration_seconds,
                message="Decoding image frames",
            )

            def frame_loader(index: int, target_size: tuple[int, int] | None) -> _DecodedFrame:
                return _decode_image_cell(
                    cells[index],
                    image_root,
                    target_size,
                    row_index=index,
                )

            async def on_progress(
                encoded_seconds: float,
                fraction: float | None,
                encoder: str,
                message: str | None,
            ) -> None:
                await job._update(
                    ProxyStatus.RUNNING,
                    fraction=fraction,
                    encoded_seconds=encoded_seconds,
                    duration_seconds=duration_seconds,
                    encoder=encoder,
                    message=message,
                )

            encoder = await self.transcoder.transcode_images(
                frame_count=len(cells),
                frame_loader=frame_loader,
                fps=fps,
                output_path=temp_path,
                progress=on_progress,
            )
            if parquet_source.fingerprint() != fingerprint:
                raise MediaError("Parquet source changed while its image proxy was generated")
            cached_path = self.cache.commit(job.cache_key, temp_path)
            file_stat = cached_path.stat()
            record = ProxyRecord(
                cache_key=job.cache_key,
                path=cached_path,
                cache_root=self.cache.root,
                source_asset_id=parquet_source.asset_id,
                source_fingerprint=fingerprint,
                start_seconds=0.0,
                duration_seconds=duration_seconds,
                encoder=encoder,
                size=file_stat.st_size,
            )
            await job._succeed(record)
        except asyncio.CancelledError as exc:
            await job._fail(exc)
            raise
        except BaseException as exc:
            await job._fail(exc)
        finally:
            temp_path.unlink(missing_ok=True)

    def _remember(self, cache_key: str, job: ProxyJob) -> None:
        self._jobs[cache_key] = job
        self._jobs.move_to_end(cache_key)
        while len(self._jobs) > self.history_limit:
            oldest_key, oldest = next(iter(self._jobs.items()))
            if not oldest.done:
                break
            self._jobs.pop(oldest_key, None)

    @classmethod
    def _cache_key(
        cls,
        fingerprint: SourceFingerprint,
        *,
        feature_key: str,
        episode_index: int,
        fps: float,
        image_root: Path,
    ) -> str:
        payload = {
            "source": fingerprint.as_dict(),
            "feature_key": feature_key,
            "episode_index": episode_index,
            "fps": fps,
            "image_root": str(image_root),
            "cache_version": cls.CACHE_VERSION,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "ByteRange",
    "ByteRangeError",
    "ExternalLRUCache",
    "FFmpegEncodeError",
    "FFmpegImageTranscoder",
    "FFmpegTranscoder",
    "FFprobeCache",
    "FFprobeError",
    "FileSlice",
    "H264ProxyManager",
    "ImageSequenceDependencyError",
    "ImageSequenceError",
    "MediaError",
    "MediaProbe",
    "MediaSource",
    "ParquetImageProxyManager",
    "ProxyJob",
    "ProxyJobError",
    "ProxyProgress",
    "ProxyRecord",
    "ProxyStatus",
    "SourceFingerprint",
    "UnsafeMediaPath",
    "UnsupportedImageCell",
    "parse_byte_range",
    "prepare_file_slice",
]
