from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from lerobot_viewer.datasets import DatasetRegistry, V2DatasetAdapter, V3DatasetAdapter
from lerobot_viewer.domain import (
    FolderEntryKind,
    InvalidDatasetError,
    PathOutsideRootError,
    StateFeatureNotFoundError,
    json_safe_number,
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def _write_parquet(path: Path, values: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(values), path)


def _make_v2(root: Path) -> Path:
    dataset = root / "group" / "v2_dataset"
    info = {
        "codebase_version": "v2.1",
        "robot_type": "test_bot",
        "total_episodes": 2,
        "total_frames": 5,
        "total_tasks": 1,
        "chunks_size": 1000,
        "fps": 10,
        "data_path": "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet",
        "video_path": (
            "videos/chunk-{episode_chunk:03d}/{video_key}/"
            "episode_{episode_index:06d}.mp4"
        ),
        "features": {
            "observation.images.camera": {
                "dtype": "video",
                "shape": [32, 32, 3],
                "names": ["height", "width", "channel"],
                "info": {
                    "video.width": 32,
                    "video.height": 32,
                    "video.fps": 10,
                    "video.codec": "h264",
                    "video.pix_fmt": "yuv420p",
                },
            },
            "observation.state": {
                "dtype": "float32",
                "shape": [2],
                "names": ["joint_a", "joint_b"],
            },
            "action": {
                "dtype": "float32",
                "shape": [2],
                "names": ["target_a", "target_b"],
            },
            "teleoperated": {"dtype": "bool", "shape": [1], "names": None},
            "weight": {"dtype": "float32", "shape": [1], "names": None},
            "timestep": {"dtype": "int64", "shape": [1], "names": None},
            "timestamp": {"dtype": "float32", "shape": [1], "names": None},
            "frame_index": {"dtype": "int64", "shape": [1], "names": None},
            "episode_index": {"dtype": "int64", "shape": [1], "names": None},
        },
    }
    _write_json(dataset / "meta" / "info.json", info)
    _write_jsonl(
        dataset / "meta" / "episodes.jsonl",
        [
            {
                "episode_index": 0,
                "length": 2,
                "tasks": "pick",
                "videos": {
                    "observation.images.camera": (
                        "videos/chunk-000/observation.images.camera/episode_000000.mp4"
                    )
                },
            },
            {"episode_index": 1, "length": 3, "tasks": ["place"]},
        ],
    )
    _write_jsonl(dataset / "meta" / "tasks.jsonl", [{"task_index": 0, "task": "pick"}])
    _write_jsonl(dataset / "meta" / "episodes_stats.jsonl", [])
    _write_json(
        dataset / "meta" / "debug" / "episode-000001.json",
        {
            "version": 1,
            "episode_index": 1,
            "episode_length": 3,
            "events": [
                {
                    "frame_index": 0,
                    "events": [
                        {"event": "INFERENCE_START", "timestamp_ns": 1_000_000_000}
                    ],
                },
                {
                    "frame_index": 1,
                    "events": [
                        {"event": "CHUNK_RENEWED", "timestamp_ns": 1_500_000_000},
                        {"timestamp_ns": 1_600_000_000},
                    ],
                },
                {
                    "frame_index": 99,
                    "events": [
                        {"event": "CHUNK_EXHAUSTED", "timestamp_ns": "2500000000"}
                    ],
                },
            ],
        },
    )

    _write_parquet(
        dataset / "data" / "chunk-000" / "episode_000000.parquet",
        {
            "observation.state": [[1.0, 2.0], [3.0, 4.0]],
            "action": [[0.1, 0.2], [0.3, 0.4]],
            "teleoperated": [[False], [True]],
            "weight": [[0.5], [0.6]],
            "timestep": [[0], [1]],
            "timestamp": [0.0, 0.1],
            "frame_index": [0, 1],
            "episode_index": [0, 0],
        },
    )
    _write_parquet(
        dataset / "data" / "chunk-000" / "episode_000001.parquet",
        {
            "observation.state": [[5.0, 6.0], [7.0, 8.0], [float("nan"), 9.0]],
            "action": [[0.5, 0.6], [0.7, 0.8], [0.9, 1.0]],
            "teleoperated": [[False], [True], [True]],
            "weight": [[0.7], [0.8], [0.9]],
            "timestep": [[0], [1], [2]],
            # Invalid/non-monotonic timestamps must trigger whole-episode
            # frame/fps fallback rather than mixing two clocks.
            "timestamp": [7.0, 6.0, 8.0],
            "frame_index": [0, 1, 2],
            "episode_index": [1, 1, 1],
        },
    )
    for episode_index in (0, 1):
        media = (
            dataset
            / "videos"
            / "chunk-000"
            / "observation.images.camera"
            / f"episode_{episode_index:06d}.mp4"
        )
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"read-only fixture")
    return dataset


def _make_v3(root: Path) -> Path:
    dataset = root / "v3_dataset"
    info = {
        "codebase_version": "v3.0",
        "robot_type": "test_bot",
        "total_episodes": 3,
        "total_frames": 7,
        "total_tasks": 1,
        "chunks_size": 1000,
        "fps": 20,
        "data_path": "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet",
        "video_path": (
            "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4"
        ),
        "features": {
            "observation.images.camera": {
                "dtype": "video",
                "shape": [16, 16, 3],
                "names": ["height", "width", "channel"],
                "info": {"video.codec": "h264", "video.fps": 20},
            },
            # Deliberately declared without episode locator or files.
            "observation.images.missing": {
                "dtype": "video",
                "shape": [16, 16, 3],
                "names": ["height", "width", "channel"],
            },
            "observation.images.embedded": {
                "dtype": "image",
                "shape": [16, 16, 3],
                "names": ["height", "width", "channel"],
            },
            "observation.state.pose": {
                "dtype": "float32",
                "shape": [2],
                "names": ["x", "y"],
            },
            "action": {
                "dtype": "float32",
                "shape": [2],
                "names": ["vx", "vy"],
            },
            "teleoperated": {"dtype": "int64", "shape": [1], "names": None},
            "timestamp": {"dtype": "float32", "shape": [1], "names": None},
            "frame_index": {"dtype": "int64", "shape": [1], "names": None},
            "episode_index": {"dtype": "int64", "shape": [1], "names": None},
        },
    }
    _write_json(dataset / "meta" / "info.json", info)

    _write_parquet(
        dataset / "meta" / "episodes" / "chunk-000" / "file-000.parquet",
        {
            "episode_index": [0, 1, 2],
            "tasks": [["pick"], ["place"], ["reset"]],
            "length": [2, 3, 2],
            "data/chunk_index": [0, 0, 0],
            "data/file_index": [0, 0, 1],
            "dataset_from_index": [0, 2, 5],
            "dataset_to_index": [2, 5, 7],
            "videos/observation.images.camera/chunk_index": [0, 0, 0],
            "videos/observation.images.camera/file_index": [0, 0, 1],
            "videos/observation.images.camera/from_timestamp": [0.0, 4.0, 0.0],
            "videos/observation.images.camera/to_timestamp": [0.1, 4.15, 0.1],
        },
    )
    _write_parquet(
        dataset / "data" / "chunk-000" / "file-000.parquet",
        {
            "observation.state.pose": [
                [0.0, 0.5],
                [1.0, 1.5],
                [10.0, 10.5],
                [11.0, 11.5],
                [12.0, 12.5],
            ],
            "action": [[0.0, 0.1], [0.2, 0.3], [1.0, 1.1], [1.2, 1.3], [1.4, 1.5]],
            "teleoperated": [[0], [1], [0], [1], [1]],
            "timestamp": [0.0, 0.05, 0.0, 0.05, 0.1],
            "frame_index": [0, 1, 0, 1, 2],
            "episode_index": [0, 0, 1, 1, 1],
            "observation.images.embedded": [b"a", b"b", b"c", b"d", b"e"],
        },
    )
    _write_parquet(
        dataset / "data" / "chunk-000" / "file-001.parquet",
        {
            "observation.state.pose": [[20.0, 20.5], [21.0, 21.5]],
            "action": [[2.0, 2.1], [2.2, 2.3]],
            "teleoperated": [[0], [1]],
            "timestamp": [0.0, 0.05],
            "frame_index": [0, 1],
            "episode_index": [2, 2],
            "observation.images.embedded": [b"f", b"g"],
        },
    )
    for file_index in (0, 1):
        media = (
            dataset
            / "videos"
            / "observation.images.camera"
            / "chunk-000"
            / f"file-{file_index:03d}.mp4"
        )
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"read-only fixture")
    return dataset


def test_discovery_browse_pagination_and_v2_timeline(tmp_path: Path) -> None:
    dataset = _make_v2(tmp_path)
    registry = DatasetRegistry(tmp_path)

    summaries = registry.discover()
    assert [summary.id for summary in summaries] == ["group/v2_dataset"]
    root_listing = registry.browse()
    assert [(item.name, item.kind) for item in root_listing.entries] == [
        ("group", FolderEntryKind.DIRECTORY)
    ]
    group_listing = registry.browse("group")
    assert group_listing.entries[0].kind == FolderEntryKind.DATASET

    adapter = registry.open("group/v2_dataset")
    assert isinstance(adapter, V2DatasetAdapter)
    page = adapter.episodes(offset=1, limit=1)
    assert page.total == 2
    assert page.has_more is False
    assert page.items[0].episode_index == 1
    assert page.items[0].tasks == ("place",)

    manifest = adapter.manifest(1)
    assert manifest.media[0].available is True
    assert manifest.media[0].relative_path.endswith("episode_000001.mp4")
    assert manifest.episode.duration_seconds == pytest.approx(0.3)

    timeline = adapter.state_timeline(1)
    assert timeline.timestamps == (0.0, pytest.approx(0.1), pytest.approx(0.2))
    assert timeline.frame_indices == (0, 1, 2)
    assert [dimension.name for dimension in timeline.features[0].dimensions] == [
        "joint_a",
        "joint_b",
    ]
    assert timeline.features[0].dimensions[0].values == (5.0, 7.0, None)
    actions = adapter.action_timeline(1)
    assert [dimension.name for dimension in actions.features[0].dimensions] == [
        "target_a",
        "target_b",
    ]
    assert actions.features[0].dimensions[0].values == (0.5, 0.7, 0.9)
    teleoperation = adapter.teleoperation_timeline(1)
    assert teleoperation.features[0].dimensions[0].values == (0, 1, 1)
    extras = adapter.extra_feature_timeline(1)
    assert [feature.feature_key for feature in extras.features] == ["teleoperated", "weight"]
    assert extras.features[1].dimensions[0].values == (0.7, 0.8, 0.9)

    debug = adapter.debug_events(1)
    assert [event.event for event in debug.events] == [
        "INFERENCE_START",
        "CHUNK_RENEWED",
        "CHUNK_EXHAUSTED",
    ]
    assert [event.frame_index for event in debug.events] == [0, 1, 2]
    assert [event.relative_timestamp_seconds for event in debug.events] == pytest.approx(
        [0.0, 0.5, 1.5]
    )
    assert {warning.code for warning in debug.warnings} == {
        "invalid_debug_event",
        "debug_event_frame_clamped",
    }
    assert adapter.debug_events(0).events == ()

    with pytest.raises(StateFeatureNotFoundError):
        adapter.state_timeline(0, feature_keys=["observation.state.unknown"])

    # All files beneath the fixture remain present after read operations.
    assert (dataset / "meta" / "info.json").is_file()


def test_v3_mixed_packing_segments_and_missing_media(tmp_path: Path) -> None:
    _make_v3(tmp_path)
    adapter = DatasetRegistry(tmp_path).open("v3_dataset")
    assert isinstance(adapter, V3DatasetAdapter)

    timeline = adapter.state_timeline(1)
    assert timeline.frame_indices == (0, 1, 2)
    assert timeline.features[0].dimensions[0].values == (10.0, 11.0, 12.0)
    actions = adapter.action_timeline(1)
    assert actions.features[0].dimensions[0].values == (1.0, 1.2, 1.4)
    teleoperation = adapter.teleoperation_timeline(1)
    assert teleoperation.features[0].dimensions[0].values == (0, 1, 1)
    # The second file begins at global dataset offset five but local row zero.
    second_file_timeline = adapter.state_timeline(2)
    assert second_file_timeline.features[0].dimensions[0].values == (20.0, 21.0)

    manifest = adapter.manifest(1)
    camera = next(item for item in manifest.media if item.feature_key.endswith("camera"))
    missing = next(item for item in manifest.media if item.feature_key.endswith("missing"))
    embedded = next(item for item in manifest.media if item.feature_key.endswith("embedded"))
    assert camera.start_time_seconds == 4.0
    assert camera.end_time_seconds == pytest.approx(4.15)
    assert camera.available is True
    assert missing.available is False
    assert embedded.available is True
    assert embedded.container == "parquet"
    assert embedded.relative_path.endswith("data/chunk-000/file-000.parquet")
    assert {warning.code for warning in manifest.warnings} >= {
        "inferred_media_locator",
        "missing_media",
    }


def test_registry_rejects_traversal_and_nested_symlink_escape(tmp_path: Path) -> None:
    launch_root = tmp_path / "launch"
    outside = tmp_path / "outside"
    launch_root.mkdir()
    outside.mkdir()
    (launch_root / "escape").symlink_to(outside, target_is_directory=True)
    registry = DatasetRegistry(launch_root)

    assert registry.discover() == ()
    assert registry.browse().entries == ()
    with pytest.raises(PathOutsideRootError):
        registry.open("../outside")
    with pytest.raises(PathOutsideRootError):
        registry.open("escape")


def test_discovery_skips_malformed_features_and_escaping_info_symlink(
    tmp_path: Path,
) -> None:
    launch = tmp_path / "launch"
    _make_v2(launch)

    malformed = launch / "malformed"
    _write_json(
        malformed / "meta" / "info.json",
        {
            "codebase_version": "v2.1",
            "total_episodes": 0,
            "total_frames": 0,
            "fps": 30,
            "features": {
                "observation.state": {
                    "dtype": "float32",
                    "shape": "not-a-shape",
                    "names": None,
                }
            },
        },
    )

    outside_info = tmp_path / "outside-info.json"
    outside_info.write_text(
        json.dumps(
            {
                "codebase_version": "v2.1",
                "total_episodes": 0,
                "total_frames": 0,
                "fps": 30,
                "features": {},
            }
        ),
        encoding="utf-8",
    )
    escaping_meta = launch / "escaping-info" / "meta"
    escaping_meta.mkdir(parents=True)
    (escaping_meta / "info.json").symlink_to(outside_info)

    registry = DatasetRegistry(launch)
    assert [summary.id for summary in registry.discover()] == ["group/v2_dataset"]
    with pytest.raises(InvalidDatasetError):
        registry.open("malformed")
    with pytest.raises(PathOutsideRootError):
        registry.open("escaping-info")


def test_registry_rescan_invalidates_cached_adapter_metadata(tmp_path: Path) -> None:
    dataset = _make_v2(tmp_path)
    registry = DatasetRegistry(tmp_path)
    before = registry.open("group/v2_dataset")
    assert before.summary.robot_type == "test_bot"

    info_path = dataset / "meta" / "info.json"
    updated = json.loads(info_path.read_text(encoding="utf-8"))
    updated["robot_type"] = "updated_bot"
    _write_json(info_path, updated)

    summaries = registry.rescan()
    after = registry.open("group/v2_dataset")
    assert after is not before
    assert summaries[0].robot_type == "updated_bot"
    assert after.summary.robot_type == "updated_bot"


def test_declared_cameras_without_templates_still_have_missing_media_sources(
    tmp_path: Path,
) -> None:
    common_features = {
        "observation.images.video": {
            "dtype": "video",
            "shape": [8, 8, 3],
            "names": ["height", "width", "channel"],
        },
        "observation.images.embedded": {
            "dtype": "image",
            "shape": [8, 8, 3],
            "names": ["height", "width", "channel"],
        },
    }

    v2 = tmp_path / "v2-no-paths"
    _write_json(
        v2 / "meta" / "info.json",
        {
            "codebase_version": "v2.1",
            "total_episodes": 1,
            "total_frames": 2,
            "fps": 10,
            "features": common_features,
        },
    )
    _write_jsonl(
        v2 / "meta" / "episodes.jsonl",
        [{"episode_index": 0, "length": 2}],
    )

    v3 = tmp_path / "v3-no-paths"
    _write_json(
        v3 / "meta" / "info.json",
        {
            "codebase_version": "v3.0",
            "total_episodes": 1,
            "total_frames": 2,
            "fps": 10,
            "features": common_features,
        },
    )
    _write_parquet(
        v3 / "meta" / "episodes" / "chunk-000" / "file-000.parquet",
        {
            "episode_index": [0],
            "length": [2],
            "data/chunk_index": [0],
            "data/file_index": [0],
            "dataset_from_index": [0],
            "dataset_to_index": [2],
        },
    )

    registry = DatasetRegistry(tmp_path)
    for dataset_id in ("v2-no-paths", "v3-no-paths"):
        adapter = registry.open(dataset_id)
        manifest = adapter.manifest(0)
        assert {source.feature_key for source in manifest.media} == set(common_features)
        assert all(not source.available for source in manifest.media)
        assert all(source.warning is not None for source in manifest.media)
        assert {warning.code for warning in manifest.warnings} == {
            "missing_media_path" if dataset_id.startswith("v2") else "missing_video_template",
            "missing_data_template" if dataset_id.startswith("v2") else "missing_data_locator",
        }


def test_state_features_require_numeric_declaration_and_arrow_column(
    tmp_path: Path,
) -> None:
    dataset = _make_v2(tmp_path)
    info_path = dataset / "meta" / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info["features"]["observation.state.label"] = {
        "dtype": "string",
        "shape": [1],
    }
    info["features"]["observation.state.malformed"] = {
        "dtype": "float32",
        "shape": [1],
    }
    _write_json(info_path, info)
    _write_parquet(
        dataset / "data" / "chunk-000" / "episode_000000.parquet",
        {
            "observation.state": [[1.0, 2.0], [3.0, 4.0]],
            "observation.state.label": ["open", "closed"],
            # Declared numeric but physically nonnumeric: it must never be
            # projected into a plot or passed to float conversion.
            "observation.state.malformed": ["bad", "worse"],
            "timestamp": [0.0, 0.1],
            "frame_index": [0, 1],
            "episode_index": [0, 0],
        },
    )

    adapter = DatasetRegistry(tmp_path).open("group/v2_dataset")
    assert "observation.state.label" not in {
        feature.key for feature in adapter.summary.state_features
    }
    timeline = adapter.state_timeline(0)
    assert [feature.feature_key for feature in timeline.features] == ["observation.state"]
    assert "non_numeric_state_column" in {warning.code for warning in timeline.warnings}
    assert json_safe_number("not-a-number") is None
    assert json_safe_number(object()) is None


def test_mapping_feature_dimension_names_are_supported_and_validated(
    tmp_path: Path,
) -> None:
    dataset = _make_v3(tmp_path)
    info_path = dataset / "meta" / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info["features"]["observation.state.pose"]["names"] = {"axes": ["x", "y"]}
    info["features"]["observation.target_uv"] = {
        "dtype": "float32",
        "shape": [2, 2],
        "names": {"cameras": ["head", "palm"], "coords": ["u", "v"]},
    }
    info["features"]["observation.camera_extrinsics"] = {
        "dtype": "float32",
        "shape": [2, 2, 2],
        "names": {"cameras": ["head", "palm"], "matrix": ["row", "col"]},
    }
    info["features"]["observation.images.camera"]["names"] = {
        "height": None,
        "width": None,
        "channels": ["r", "g", "b"],
    }
    _write_json(info_path, info)

    data_path = dataset / "data" / "chunk-000" / "file-000.parquet"
    _write_parquet(
        data_path,
        {
            "observation.state.pose": [
                [0.0, 0.5],
                [1.0, 1.5],
                [10.0, 10.5],
                [11.0, 11.5],
                [12.0, 12.5],
            ],
            "observation.target_uv": [
                [[0.1, 0.2], [0.3, 0.4]],
                [[0.5, 0.6], [0.7, 0.8]],
                [[0.1, 0.2], [0.3, 0.4]],
                [[0.5, 0.6], [0.7, 0.8]],
                [[0.9, 1.0], [1.1, 1.2]],
            ],
            "observation.camera_extrinsics": [
                [[[1.0, 0.0], [0.0, 1.0]], [[2.0, 0.0], [0.0, 2.0]]]
                for _ in range(5)
            ],
            "action": [[0.0, 0.1], [0.2, 0.3], [1.0, 1.1], [1.2, 1.3], [1.4, 1.5]],
            "teleoperated": [[0], [1], [0], [1], [1]],
            "timestamp": [0.0, 0.05, 0.0, 0.05, 0.1],
            "frame_index": [0, 1, 0, 1, 2],
            "episode_index": [0, 0, 1, 1, 1],
            "observation.images.embedded": [b"a", b"b", b"c", b"d", b"e"],
        },
    )

    adapter = DatasetRegistry(tmp_path).open("v3_dataset")
    state = adapter.state_timeline(0)
    assert [dim.name for dim in state.features[0].dimensions] == ["x", "y"]

    extras = adapter.extra_feature_timeline(0)
    extra_by_key = {feature.feature_key: feature for feature in extras.features}
    assert [dim.name for dim in extra_by_key["observation.target_uv"].dimensions] == [
        "head.u",
        "head.v",
        "palm.u",
        "palm.v",
    ]
    assert extra_by_key["observation.target_uv"].dimensions[0].values == pytest.approx(
        (0.1, 0.5)
    )
    assert [
        dim.name for dim in extra_by_key["observation.camera_extrinsics"].dimensions
    ] == [f"dim_{index}" for index in range(8)]

    invalid = tmp_path / "invalid_mapping_names"
    _write_json(
        invalid / "meta" / "info.json",
        {
            "codebase_version": "v3.0",
            "total_episodes": 0,
            "total_frames": 0,
            "fps": 30,
            "features": {
                "observation.state": {
                    "dtype": "float32",
                    "shape": [2],
                    "names": {"axes": "not-a-list"},
                }
            },
        },
    )
    with pytest.raises(InvalidDatasetError):
        DatasetRegistry(tmp_path).open("invalid_mapping_names")
