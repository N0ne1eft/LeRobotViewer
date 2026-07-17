from __future__ import annotations

import asyncio
import os
from io import BytesIO
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from PIL import Image

from lerobot_viewer.media import (
    ByteRangeError,
    ExternalLRUCache,
    FFmpegEncodeError,
    FFmpegTranscoder,
    FFprobeCache,
    H264ProxyManager,
    MediaProbe,
    MediaSource,
    ParquetImageProxyManager,
    ProxyJobError,
    ProxyStatus,
    UnsafeMediaPath,
    parse_byte_range,
    prepare_file_slice,
)


def _write_source(root: Path, name: str = "camera.mp4", data: bytes = b"source") -> MediaSource:
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return MediaSource.from_path(root, name)


def test_media_source_rejects_traversal_and_symlink_escape(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset"
    source = _write_source(dataset, "videos/camera.mp4")
    assert source.path == (dataset / "videos/camera.mp4").resolve()
    assert source.relative_path.as_posix() == "videos/camera.mp4"

    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    with pytest.raises(UnsafeMediaPath):
        MediaSource.from_path(dataset, outside)

    escape = dataset / "videos" / "escape.mp4"
    escape.symlink_to(outside)
    with pytest.raises(UnsafeMediaPath):
        MediaSource.from_path(dataset, escape)


def test_media_source_fingerprint_detects_replacement(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset")
    before = source.fingerprint()
    source.path.write_bytes(b"a different source")
    after = source.fingerprint()
    assert before != after


@pytest.mark.parametrize(
    ("header", "size", "expected"),
    [
        (None, 10, None),
        ("bytes=0-4", 10, (0, 4, 5)),
        ("bytes=5-", 10, (5, 9, 5)),
        ("bytes=-3", 10, (7, 9, 3)),
        ("bytes=-30", 10, (0, 9, 10)),
        ("bytes=7-99", 10, (7, 9, 3)),
    ],
)
def test_parse_single_byte_range(
    header: str | None, size: int, expected: tuple[int, int, int] | None
) -> None:
    parsed = parse_byte_range(header, size)
    if expected is None:
        assert parsed is None
    else:
        assert parsed is not None
        assert (parsed.start, parsed.end, parsed.length) == expected


@pytest.mark.parametrize(
    "header",
    [
        "items=0-1",
        "bytes=",
        "bytes=0-1,4-5",
        "bytes=a-b",
        "bytes=8-7",
        "bytes=10-",
        "bytes=-0",
    ],
)
def test_invalid_or_unsatisfiable_ranges_are_416_ready(header: str) -> None:
    with pytest.raises(ByteRangeError) as caught:
        parse_byte_range(header, 10)
    assert caught.value.headers == {
        "Accept-Ranges": "bytes",
        "Content-Range": "bytes */10",
    }


def test_prepare_file_slice_builds_framework_neutral_response(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset", data=b"0123456789")
    response = prepare_file_slice(source, "bytes=2-5", chunk_size=2)

    assert response.status_code == 206
    assert response.headers["Content-Range"] == "bytes 2-5/10"
    assert response.headers["Content-Length"] == "4"
    assert response.headers["Accept-Ranges"] == "bytes"
    assert response.headers["Content-Type"] == "video/mp4"
    assert b"".join(response.iter_bytes()) == b"2345"


def test_prepare_empty_file_without_range(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset", data=b"")
    response = prepare_file_slice(source, None)
    assert response.status_code == 200
    assert response.headers["Content-Length"] == "0"
    assert b"".join(response.iter_bytes()) == b""


class _CountingProbe(FFprobeCache):
    def __init__(self) -> None:
        super().__init__(max_entries=2)
        self.calls = 0

    async def _probe_uncached(self, path: Path) -> MediaProbe:
        self.calls += 1
        await asyncio.sleep(0.02)
        return MediaProbe(
            codec_name="h264",
            codec_tag="avc1",
            profile="High",
            pixel_format="yuv420p",
            width=1280,
            height=720,
            duration_seconds=2.0,
            frame_rate=30.0,
            frame_count=60,
        )


async def test_ffprobe_cache_deduplicates_and_invalidates_by_fingerprint(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset")
    probes = _CountingProbe()

    first, second = await asyncio.gather(probes.probe(source), probes.probe(source))
    assert first == second
    assert first.mime_codec == "avc1"
    assert probes.calls == 1

    assert await probes.probe(source) == first
    assert probes.calls == 1

    source.path.write_bytes(b"source changed and grew")
    assert await probes.probe(source) == first
    assert probes.calls == 2


def test_external_lru_cache_commits_atomically_and_evicts_oldest(tmp_path: Path) -> None:
    cache = ExternalLRUCache(tmp_path / "cache", max_bytes=10)
    first_key = "a" * 64
    second_key = "b" * 64

    first_temp = cache.new_temp_path(first_key)
    first_temp.write_bytes(b"12345678")
    first = cache.commit(first_key, first_temp)
    assert first.exists()
    assert not first_temp.exists()
    os.utime(first, ns=(1, 1))

    second_temp = cache.new_temp_path(second_key)
    second_temp.write_bytes(b"abcdefgh")
    second = cache.commit(second_key, second_temp)

    assert not first.exists()
    assert second.read_bytes() == b"abcdefgh"
    assert cache.lookup(second_key) == second


def test_external_lru_cache_rejects_dataset_overlap_and_foreign_temp(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    nested_cache = ExternalLRUCache(dataset / ".cache", max_bytes=100)
    with pytest.raises(UnsafeMediaPath):
        nested_cache.ensure_external_to(dataset)

    external_cache = ExternalLRUCache(tmp_path / "external-cache", max_bytes=100)
    external_cache.ensure_external_to(dataset)
    foreign_temp = tmp_path / "foreign.mp4"
    foreign_temp.write_bytes(b"not in cache")
    with pytest.raises(UnsafeMediaPath):
        external_cache.commit("c" * 64, foreign_temp)


class _FallbackTranscoder(FFmpegTranscoder):
    def __init__(self) -> None:
        super().__init__(prefer_nvenc=True)
        self.attempts: list[str] = []

    async def _supports_nvenc(self) -> bool:
        return True

    async def _encode_attempt(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        encoder: str,
        progress: object,
    ) -> None:
        self.attempts.append(encoder)
        if encoder == "h264_nvenc":
            raise FFmpegEncodeError(encoder, "no compatible GPU")
        output_path.write_bytes(b"h264 proxy")


async def test_ffmpeg_transcoder_falls_back_from_nvenc_to_libx264(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset")
    transcoder = _FallbackTranscoder()
    messages: list[str | None] = []

    async def progress(
        encoded_seconds: float,
        fraction: float | None,
        encoder: str,
        message: str | None,
    ) -> None:
        messages.append(message)

    output = tmp_path / "proxy.mp4"
    encoder = await transcoder.transcode(
        source,
        output,
        start_seconds=0,
        duration_seconds=1,
        progress=progress,
    )
    assert encoder == "libx264"
    assert transcoder.attempts == ["h264_nvenc", "libx264"]
    assert "NVENC failed; retrying with libx264" in messages
    assert output.read_bytes() == b"h264 proxy"


class _ForcedNvencTranscoder(FFmpegTranscoder):
    def __init__(self) -> None:
        super().__init__(encoder="h264_nvenc")
        self.attempts: list[str] = []
        self.probe_calls = 0

    async def _supports_nvenc(self) -> bool:
        self.probe_calls += 1
        return False

    async def _encode_attempt(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        encoder: str,
        progress: object,
    ) -> None:
        self.attempts.append(encoder)
        raise FFmpegEncodeError(encoder, "synthetic forced failure")


async def test_explicit_nvenc_is_forced_without_probe_or_cpu_fallback(
    tmp_path: Path,
) -> None:
    source = _write_source(tmp_path / "dataset")
    transcoder = _ForcedNvencTranscoder()

    async def progress(
        encoded_seconds: float,
        fraction: float | None,
        encoder: str,
        message: str | None,
    ) -> None:
        return None

    with pytest.raises(FFmpegEncodeError, match="synthetic forced failure"):
        await transcoder.transcode(
            source,
            tmp_path / "proxy.mp4",
            start_seconds=0,
            duration_seconds=1,
            progress=progress,
        )

    assert transcoder.probe_calls == 0
    assert transcoder.attempts == ["h264_nvenc"]


class _FakeTranscoder:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def transcode(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        progress: object,
    ) -> str:
        self.calls += 1
        callback = progress
        await callback(0.25, 0.25, "libx264", None)  # type: ignore[operator]
        await asyncio.sleep(0.02)
        if self.fail:
            raise FFmpegEncodeError("libx264", "synthetic failure")
        output_path.write_bytes(b"proxy bytes")
        await callback(1.0, 1.0, "libx264", None)  # type: ignore[operator]
        return "libx264"


async def test_proxy_manager_deduplicates_jobs_and_exposes_progress(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset")
    cache = ExternalLRUCache(tmp_path / "cache", max_bytes=1024)
    transcoder = _FakeTranscoder()
    manager = H264ProxyManager(cache, transcoder=transcoder)  # type: ignore[arg-type]

    first = await manager.request(source, duration_seconds=1.0)
    second = await manager.request(source, duration_seconds=1.0)
    assert first is second

    collect = asyncio.create_task(_collect_updates(first))
    record = await asyncio.wait_for(first.wait(), timeout=2)
    updates = await asyncio.wait_for(collect, timeout=2)
    assert transcoder.calls == 1
    assert record.path.read_bytes() == b"proxy bytes"
    assert updates[0].status in {ProxyStatus.QUEUED, ProxyStatus.RUNNING}
    assert updates[-1].status is ProxyStatus.READY
    assert updates[-1].fraction == 1.0

    # A fresh manager observes only the atomically published cache entry.
    fresh_transcoder = _FakeTranscoder()
    fresh_manager = H264ProxyManager(cache, transcoder=fresh_transcoder)  # type: ignore[arg-type]
    cached_job = await fresh_manager.request(source, duration_seconds=1.0)
    cached_record = await cached_job.wait()
    assert fresh_transcoder.calls == 0
    assert cached_record.encoder == "cached"

    # A cache entry replaced after publication must never become an arbitrary
    # file-serving primitive.
    outside = tmp_path / "outside-secret"
    outside.write_bytes(b"secret")
    record.path.unlink()
    record.path.symlink_to(outside)
    with pytest.raises(UnsafeMediaPath):
        prepare_file_slice(record, None)


async def test_proxy_job_reports_failure_and_removes_temp(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "dataset")
    cache = ExternalLRUCache(tmp_path / "cache", max_bytes=1024)
    transcoder = _FakeTranscoder(fail=True)
    manager = H264ProxyManager(cache, transcoder=transcoder)  # type: ignore[arg-type]

    job = await manager.request(source, duration_seconds=1.0)
    with pytest.raises(ProxyJobError, match="synthetic failure"):
        await job.wait()
    assert job.snapshot().status is ProxyStatus.FAILED
    assert list(cache.root.glob("*.tmp.mp4")) == []


class _FrameCappedTranscoder:
    def __init__(self) -> None:
        self.max_frames: list[int | None] = []

    async def transcode(
        self,
        source: MediaSource,
        output_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float | None,
        max_frames: int | None = None,
        progress: object,
    ) -> str:
        self.max_frames.append(max_frames)
        output_path.write_bytes(b"bounded proxy")
        return "libx264"


async def test_proxy_manager_forwards_and_keys_episode_frame_ceiling(
    tmp_path: Path,
) -> None:
    source = _write_source(tmp_path / "dataset")
    cache = ExternalLRUCache(tmp_path / "cache", max_bytes=1024)
    transcoder = _FrameCappedTranscoder()
    manager = H264ProxyManager(cache, transcoder=transcoder)  # type: ignore[arg-type]

    capped = await manager.request(source, duration_seconds=0.1, max_frames=3)
    await capped.wait()
    differently_capped = await manager.request(
        source,
        duration_seconds=0.1,
        max_frames=4,
    )
    await differently_capped.wait()

    assert capped.cache_key != differently_capped.cache_key
    assert transcoder.max_frames == [3, 4]


async def _collect_updates(job: object) -> list[object]:
    updates = []
    async for update in job.updates():  # type: ignore[attr-defined]
        updates.append(update)
    return updates


def _png_bytes(size: tuple[int, int], color: tuple[int, int, int]) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


def _write_image_parquet(dataset: Path) -> MediaSource:
    images = dataset / "images"
    images.mkdir(parents=True)
    (images / "path-frame.png").write_bytes(_png_bytes((3, 1), (0, 255, 0)))
    image_type = pa.struct((pa.field("bytes", pa.binary()), pa.field("path", pa.string())))
    image_values = pa.array(
        [
            {"bytes": _png_bytes((2, 2), (255, 0, 0)), "path": None},
            {"bytes": None, "path": "images/path-frame.png"},
            {"bytes": _png_bytes((1, 1), (0, 0, 255)), "path": None},
        ],
        type=image_type,
    )
    table = pa.table(
        {
            "observation.image": image_values,
            "episode_index": pa.array([3, 3, 4], type=pa.int64()),
            "unrelated.large.column": pa.array(["ignore"] * 3),
        }
    )
    parquet_path = dataset / "data" / "episode.parquet"
    parquet_path.parent.mkdir(parents=True)
    pq.write_table(table, parquet_path)
    return MediaSource.from_path(dataset, parquet_path)


class _FakeImageTranscoder:
    def __init__(self) -> None:
        self.calls = 0
        self.frame_counts: list[int] = []
        self.frame_sizes: list[tuple[int, int]] = []

    async def transcode_images(
        self,
        *,
        frame_count: int,
        frame_loader: object,
        fps: float,
        output_path: Path,
        progress: object,
    ) -> str:
        self.calls += 1
        self.frame_counts.append(frame_count)
        loader = frame_loader
        callback = progress
        first = loader(0, None)  # type: ignore[operator]
        self.frame_sizes.append((first.width, first.height))
        for index in range(1, frame_count):
            frame = loader(index, (first.width, first.height))  # type: ignore[operator]
            self.frame_sizes.append((frame.width, frame.height))
        await callback(frame_count / fps, 1.0, "libx264", None)  # type: ignore[operator]
        output_path.write_bytes(b"image proxy")
        return "libx264"


async def test_parquet_image_proxy_filters_episode_decodes_bytes_and_paths(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "dataset"
    parquet_source = _write_image_parquet(dataset)
    cache = ExternalLRUCache(tmp_path / "cache", max_bytes=1024)
    transcoder = _FakeImageTranscoder()
    manager = ParquetImageProxyManager(cache, transcoder=transcoder)  # type: ignore[arg-type]

    first = await manager.request(
        parquet_source,
        feature_key="observation.image",
        episode_index=3,
        fps=20,
    )
    second = await manager.request(
        parquet_source,
        feature_key="observation.image",
        episode_index=3,
        fps=20,
    )
    assert first is second
    record = await asyncio.wait_for(first.wait(), timeout=2)

    assert transcoder.calls == 1
    assert transcoder.frame_counts == [2]
    assert transcoder.frame_sizes == [(2, 2), (2, 2)]
    assert record.duration_seconds == pytest.approx(0.1)
    assert record.path.read_bytes() == b"image proxy"


async def test_parquet_image_proxy_reports_structured_unsupported_cell(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    image_type = pa.struct((pa.field("bytes", pa.binary()), pa.field("path", pa.string())))
    table = pa.table(
        {
            "observation.image": pa.array(
                [{"bytes": None, "path": None}], type=image_type
            ),
            "episode_index": pa.array([0], type=pa.int64()),
        }
    )
    parquet_path = dataset / "episode.parquet"
    pq.write_table(table, parquet_path)
    source = MediaSource.from_path(dataset, parquet_path)
    manager = ParquetImageProxyManager(
        ExternalLRUCache(tmp_path / "cache", max_bytes=1024),
        transcoder=_FakeImageTranscoder(),  # type: ignore[arg-type]
    )

    job = await manager.request(
        source,
        feature_key="observation.image",
        episode_index=0,
        fps=30,
    )
    with pytest.raises(ProxyJobError) as caught:
        await asyncio.wait_for(job.wait(), timeout=2)
    assert caught.value.error_code == "unsupported_image_cell"
    assert job.snapshot().error_code == "unsupported_image_cell"
