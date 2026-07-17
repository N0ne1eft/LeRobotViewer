from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lerobot_viewer.domain import (
    FeatureDescriptor,
    FeatureKind,
    PathOutsideRootError,
    VideoMetadata,
)
from lerobot_viewer.domain import (
    MediaSource as DatasetMediaSource,
)
from lerobot_viewer.media import MediaProbe
from lerobot_viewer.server import (
    _bounded_episode_media_duration,
    _is_high_bit_depth_pixel_format,
    _media_item,
    _public_dataset_error_detail,
    _redact_runtime_paths,
)


class _WholeShardProbe:
    async def probe(self, source: object) -> MediaProbe:
        return MediaProbe(
            codec_name="h264",
            codec_tag="avc1",
            profile="High",
            pixel_format="yuv420p10le",
            width=320,
            height=240,
            duration_seconds=50.0,
            frame_rate=20.0,
            frame_count=1000,
        )


async def test_media_item_uses_episode_frame_count_not_whole_shared_shard(
    tmp_path: Path,
) -> None:
    video = tmp_path / "shared.mp4"
    video.write_bytes(b"synthetic shared shard")
    source = DatasetMediaSource(
        feature_key="observation.images.front",
        path=video,
        relative_path="shared.mp4",
        start_time_seconds=4.1,
        end_time_seconds=4.25,
        codec="h264",
        container="mp4",
    )
    feature = FeatureDescriptor(
        key=source.feature_key,
        dtype="video",
        shape=(240, 320, 3),
        kind=FeatureKind.VIDEO,
        video=VideoMetadata(),
    )
    runtime = SimpleNamespace(
        settings=SimpleNamespace(
            root=tmp_path,
            cache_dir=tmp_path.parent / "cache",
            transcode="auto",
        ),
        probes=_WholeShardProbe(),
    )

    item, warning = await _media_item(
        runtime,  # type: ignore[arg-type]
        "opaque-dataset",
        20,
        source,
        feature,
        20.0,
        3,
    )

    assert warning is None
    assert item.frame_count == 3
    assert item.source_offset == 4.1
    assert item.duration == pytest.approx(0.15)
    assert item.display_only is True
    assert item.requires_proxy is True


def test_episode_media_duration_caps_rounded_or_bad_segment_metadata(
    tmp_path: Path,
) -> None:
    source = DatasetMediaSource(
        feature_key="observation.images.front",
        path=tmp_path / "shared.mp4",
        relative_path="shared.mp4",
        start_time_seconds=4.1,
        end_time_seconds=4.251,
        available=True,
    )
    assert _bounded_episode_media_duration(source, fps=20, frame_count=3) == pytest.approx(
        0.15
    )
    assert _is_high_bit_depth_pixel_format("yuv420p10le") is True
    assert _is_high_bit_depth_pixel_format("yuv420p") is False


def test_public_error_helpers_do_not_expose_absolute_roots(tmp_path: Path) -> None:
    root = tmp_path / "datasets"
    cache = tmp_path / "cache"
    runtime = SimpleNamespace(settings=SimpleNamespace(root=root, cache_dir=cache))

    unsafe = PathOutsideRootError(f"Path {tmp_path / 'outside'} escapes {root}")
    assert str(tmp_path) not in _public_dataset_error_detail(  # type: ignore[arg-type]
        runtime,
        unsafe,
    )

    diagnostic = f"failed to inspect {root / 'dataset' / 'video.mp4'}"
    redacted = _redact_runtime_paths(runtime, diagnostic)  # type: ignore[arg-type]
    assert str(root) not in redacted
    assert "<dataset-root>" in redacted
