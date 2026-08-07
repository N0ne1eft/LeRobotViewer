from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import starlette.responses

import lerobot_viewer.server as server_module
from lerobot_viewer.media import MediaProbe
from lerobot_viewer.server import create_app
from lerobot_viewer.settings import Settings


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{json.dumps(row)}\n" for row in rows),
        encoding="utf-8",
    )


def _write_parquet(path: Path, values: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(values), path)


def _make_v2(root: Path) -> tuple[Path, dict[int, bytes]]:
    dataset = root / "collection" / "v2_dataset"
    info = {
        "codebase_version": "v2.1",
        "robot_type": "integration_bot",
        "total_episodes": 2,
        "total_frames": 5,
        "total_tasks": 2,
        "chunks_size": 1000,
        "fps": 10,
        "data_path": "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet",
        "video_path": (
            "videos/chunk-{episode_chunk:03d}/{video_key}/"
            "episode_{episode_index:06d}.mp4"
        ),
        "features": {
            "observation.images.front": {
                "dtype": "video",
                "shape": [48, 64, 3],
                "names": ["height", "width", "channel"],
                "info": {
                    "video.width": 64,
                    "video.height": 48,
                    "video.fps": 10,
                    "video.codec": "h264",
                    "video.pix_fmt": "yuv420p",
                },
            },
            "observation.images.missing": {
                "dtype": "video",
                "shape": [48, 64, 3],
                "names": ["height", "width", "channel"],
                "info": {"video.codec": "h264"},
            },
            "observation.state": {
                "dtype": "float32",
                "shape": [2],
                "names": ["shoulder", "elbow"],
            },
            "action": {
                "dtype": "float32",
                "shape": [2],
                "names": ["target_x", "target_y"],
            },
            "teleoperated": {"dtype": "bool", "shape": [1]},
            "weight": {"dtype": "float32", "shape": [1]},
            "timestep": {"dtype": "int64", "shape": [1]},
            "timestamp": {"dtype": "float32", "shape": [1]},
            "frame_index": {"dtype": "int64", "shape": [1]},
            "episode_index": {"dtype": "int64", "shape": [1]},
        },
    }
    _write_json(dataset / "meta" / "info.json", info)
    _write_jsonl(
        dataset / "meta" / "episodes.jsonl",
        [
            {"episode_index": 0, "length": 2, "tasks": "pick red cube"},
            {"episode_index": 1, "length": 3, "tasks": ["place blue cube"]},
        ],
    )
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
                        {"event": "INFERENCE_START", "timestamp_ns": 2_000_000_000}
                    ],
                },
                {
                    "frame_index": 2,
                    "events": [
                        {"event": "CHUNK_RENEWED", "timestamp_ns": 2_150_000_000}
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
            # Exercise the API's all-or-nothing frame/fps timestamp fallback.
            "timestamp": [7.0, 6.0, 8.0],
            "frame_index": [0, 1, 2],
            "episode_index": [1, 1, 1],
        },
    )

    media_by_episode = {
        0: b"v2-episode-zero-media-0123456789",
        1: b"v2-episode-one-media-ABCDEFGHIJ",
    }
    for episode_index, content in media_by_episode.items():
        media = (
            dataset
            / "videos"
            / "chunk-000"
            / "observation.images.front"
            / f"episode_{episode_index:06d}.mp4"
        )
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(content)
    return dataset, media_by_episode


def _make_v3(root: Path) -> tuple[Path, bytes]:
    dataset = root / "v3_dataset"
    info = {
        "codebase_version": "v3.0",
        "robot_type": "integration_bot",
        "total_episodes": 2,
        "total_frames": 5,
        "total_tasks": 2,
        "chunks_size": 1000,
        "fps": 20,
        "data_path": "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet",
        "video_path": (
            "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4"
        ),
        "features": {
            "observation.images.front": {
                "dtype": "video",
                "shape": [32, 40, 3],
                "names": ["height", "width", "channel"],
                "info": {"video.codec": "h264", "video.fps": 20},
            },
            "observation.images.missing": {
                "dtype": "video",
                "shape": [32, 40, 3],
                "names": ["height", "width", "channel"],
                "info": {"video.codec": "h264", "video.fps": 20},
            },
            "observation.state.pose": {
                "dtype": "float32",
                "shape": [2],
                "names": ["x", "y"],
            },
            "observation.state.gripper": {
                "dtype": "float32",
                "shape": [1],
            },
            "timestamp": {"dtype": "float32", "shape": [1]},
            "frame_index": {"dtype": "int64", "shape": [1]},
            "episode_index": {"dtype": "int64", "shape": [1]},
        },
    }
    _write_json(dataset / "meta" / "info.json", info)
    _write_parquet(
        dataset / "meta" / "episodes" / "chunk-000" / "file-000.parquet",
        {
            "episode_index": [10, 20],
            "tasks": [["pick"], ["place"]],
            "length": [2, 3],
            "data/chunk_index": [0, 0],
            "data/file_index": [0, 0],
            # These are global offsets, while the shared shard starts at 100.
            "dataset_from_index": [100, 102],
            "dataset_to_index": [102, 105],
            "videos/observation.images.front/chunk_index": [0, 0],
            "videos/observation.images.front/file_index": [0, 0],
            "videos/observation.images.front/from_timestamp": [4.0, 4.1],
            "videos/observation.images.front/to_timestamp": [4.1, 4.25],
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
            "observation.state.gripper": [[0.0], [0.1], [0.7], [0.8], [0.9]],
            "timestamp": [0.0, 0.05, 8.0, 8.05, 8.1],
            "frame_index": [0, 1, 0, 1, 2],
            "episode_index": [10, 10, 20, 20, 20],
        },
    )
    media_content = b"v3-shared-video-file-0123456789"
    media = (
        dataset
        / "videos"
        / "observation.images.front"
        / "chunk-000"
        / "file-000.mp4"
    )
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(media_content)
    return dataset, media_content


class _StaticProbe:
    async def probe(self, _source: object) -> MediaProbe:
        return MediaProbe(
            codec_name="h264",
            codec_tag="avc1",
            profile="High",
            pixel_format="yuv420p",
            width=64,
            height=48,
            duration_seconds=None,
            frame_rate=20.0,
            # A packed V3 source contains multiple episodes; its full-file
            # probe count must not leak into an episode-local manifest.
            frame_count=999,
        )


@dataclass
class ViewerFixture:
    client: httpx.AsyncClient
    root: Path
    cache: Path
    dataset_ids: dict[str, str]
    v2_media: dict[int, bytes]
    v3_media: bytes


@pytest.fixture
async def viewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ViewerFixture]:
    root = tmp_path / "datasets-root"
    root.mkdir()
    _, v2_media = _make_v2(root)
    _, v3_media = _make_v3(root)
    cache = tmp_path / "viewer-cache"
    app = create_app(
        Settings(
            root=root,
            cache_dir=cache,
            open_browser=False,
            transcode="auto",
            encoder="libx264",
        )
    )
    app.state.viewer.probes = _StaticProbe()

    # The managed test sandbox deadlocks filesystem syscalls made from a worker
    # thread. Keep this synthetic integration suite deterministic while still
    # exercising the same adapter and endpoint code paths.
    async def inline_to_thread(function: Any, /, *args: Any, **kwargs: Any) -> Any:
        return function(*args, **kwargs)

    async def inline_iterator(iterator: Any) -> AsyncIterator[bytes]:
        for chunk in iterator:
            yield chunk

    monkeypatch.setattr(server_module.asyncio, "to_thread", inline_to_thread)
    monkeypatch.setattr(
        starlette.responses, "iterate_in_threadpool", inline_iterator
    )
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client,
    ):
        listed = (await client.get("/api/v1/datasets")).json()["datasets"]
        dataset_ids = {item["format"]: item["id"] for item in listed}
        yield ViewerFixture(client, root, cache, dataset_ids, v2_media, v3_media)


async def test_config_discovery_episode_pagination_and_search(
    viewer: ViewerFixture,
) -> None:
    config = await viewer.client.get("/api/v1/config")
    assert config.status_code == 200
    assert config.json() == {
        "root_name": "datasets-root",
        "read_only": True,
        "transcode": "auto",
        "encoder": "libx264",
        "version": "0.1.0",
    }
    assert config.headers["x-content-type-options"] == "nosniff"
    assert config.headers["x-frame-options"] == "DENY"
    assert config.headers["referrer-policy"] == "no-referrer"

    response = await viewer.client.get("/api/v1/datasets")
    assert response.status_code == 200
    datasets = response.json()["datasets"]
    assert [(item["relative_path"], item["format"]) for item in datasets] == [
        ("collection/v2_dataset", "v2"),
        ("v3_dataset", "v3"),
    ]
    assert all(re.fullmatch(r"[0-9a-f]{24}", item["id"]) for item in datasets)
    assert all(item["id"] != item["relative_path"] for item in datasets)
    assert {item["camera_count"] for item in datasets} == {2}

    v2_id = viewer.dataset_ids["v2"]
    page = await viewer.client.get(
        f"/api/v1/datasets/{v2_id}/episodes", params={"offset": 1, "limit": 1}
    )
    assert page.status_code == 200
    assert page.json() == {
        "items": [
            {
                "id": "1",
                "episode_index": 1,
                "label": "Episode 1",
                "length": 3,
                "duration": 0.3,
                "tasks": ["place blue cube"],
                "status": "ready",
            }
        ],
        "offset": 1,
        "limit": 1,
        "total": 2,
    }

    search = await viewer.client.get(
        f"/api/v1/datasets/{v2_id}/episodes",
        params={"search": "BLUE", "offset": 0, "limit": 10},
    )
    assert search.status_code == 200
    assert [item["episode_index"] for item in search.json()["items"]] == [1]
    assert search.json()["total"] == 1

    invalid_limit = await viewer.client.get(
        f"/api/v1/datasets/{v2_id}/episodes", params={"limit": 201}
    )
    assert invalid_limit.status_code == 422
    unknown = await viewer.client.get("/api/v1/datasets/not-an-opaque-id/episodes")
    assert unknown.status_code == 404
    assert str(viewer.root) not in unknown.text


async def test_v2_manifest_degraded_camera_and_json_safe_state(
    viewer: ViewerFixture,
) -> None:
    dataset_id = viewer.dataset_ids["v2"]
    manifest_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/1/manifest"
    )
    assert manifest_response.status_code == 200
    manifest = manifest_response.json()
    assert manifest["episode_index"] == 1
    assert manifest["frame_count"] == 3
    assert manifest["fps"] == 10
    assert manifest["tasks"] == ["place blue cube"]
    cameras = {camera["feature_key"]: camera for camera in manifest["cameras"]}
    assert cameras["observation.images.front"]["status"] == "ready"
    assert cameras["observation.images.front"]["requires_proxy"] is False
    assert cameras["observation.images.front"]["media_url"].startswith("/api/v1/")
    assert "collection/v2_dataset" not in cameras["observation.images.front"]["media_url"]
    assert cameras["observation.images.missing"]["status"] == "missing"
    assert cameras["observation.images.missing"]["media_url"] is None
    assert any("missing" in warning.lower() for warning in manifest["warnings"])

    first = await viewer.client.get(f"/api/v1/datasets/{dataset_id}/episodes/1/state")
    second = await viewer.client.get(f"/api/v1/datasets/{dataset_id}/episodes/1/state")
    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    state = first.json()
    assert state["timestamps"] == pytest.approx([0.0, 0.1, 0.2])
    assert state["frame_indices"] == [0, 1, 2]
    assert state["features"] == [
        {
            "key": "observation.state",
            "label": "observation.state",
            "dimensions": [
                {"name": "shoulder", "values": [5.0, 7.0, None]},
                {"name": "elbow", "values": [6.0, 8.0, 9.0]},
            ],
        }
    ]

    events_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/1/events"
    )
    assert events_response.status_code == 200
    assert events_response.json() == {
        "episode_index": 1,
        "episode_length": 3,
        "events": [
            {
                "event": "INFERENCE_START",
                "frame_index": 0,
                "time": 0.0,
                "timestamp_ns": "2000000000",
                "relative_timestamp": 0.0,
            },
            {
                "event": "CHUNK_RENEWED",
                "frame_index": 2,
                "time": 0.2,
                "timestamp_ns": "2150000000",
                "relative_timestamp": 0.15,
            },
        ],
        "warnings": [],
    }

    no_events = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/0/events"
    )
    assert no_events.status_code == 200
    assert no_events.json()["events"] == []

    actions_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/1/actions"
    )
    assert actions_response.status_code == 200
    actions = actions_response.json()
    assert actions["timestamps"] == pytest.approx([0.0, 0.1, 0.2])
    assert actions["features"] == [
        {
            "key": "action",
            "label": "action",
            "dimensions": [
                {"name": "target_x", "values": [0.5, 0.7, 0.9]},
                {"name": "target_y", "values": [0.6, 0.8, 1.0]},
            ],
        }
    ]

    teleoperation_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/1/teleoperation"
    )
    assert teleoperation_response.status_code == 200
    teleoperation = teleoperation_response.json()
    assert teleoperation["timestamps"] == pytest.approx([0.0, 0.1, 0.2])
    assert teleoperation["features"][0]["key"] == "teleoperated"
    assert teleoperation["features"][0]["dimensions"][0]["values"] == [0, 1, 1]

    extras_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/1/extra-features"
    )
    assert extras_response.status_code == 200
    extras = extras_response.json()
    assert [feature["key"] for feature in extras["features"]] == [
        "teleoperated",
        "weight",
    ]
    assert extras["features"][1]["dimensions"][0]["values"] == [0.7, 0.8, 0.9]


async def test_v3_shared_shard_offsets_manifest_and_state(
    viewer: ViewerFixture,
) -> None:
    dataset_id = viewer.dataset_ids["v3"]
    episodes = await viewer.client.get(f"/api/v1/datasets/{dataset_id}/episodes")
    assert episodes.status_code == 200
    assert [item["episode_index"] for item in episodes.json()["items"]] == [10, 20]

    response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/20/manifest"
    )
    assert response.status_code == 200
    manifest = response.json()
    cameras = {camera["feature_key"]: camera for camera in manifest["cameras"]}
    front = cameras["observation.images.front"]
    assert front["source_offset"] == pytest.approx(4.1)
    assert front["source_end"] == pytest.approx(4.25)
    assert front["duration"] == pytest.approx(0.15)
    assert front["frame_count"] == 3
    assert front["status"] == "ready"
    assert cameras["observation.images.missing"]["status"] == "missing"
    assert any("used another camera" in warning for warning in manifest["warnings"])

    state_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/20/state"
    )
    assert state_response.status_code == 200
    state = state_response.json()
    assert state["timestamps"] == pytest.approx([0.0, 0.05, 0.1])
    assert state["frame_indices"] == [0, 1, 2]
    features = {feature["key"]: feature for feature in state["features"]}
    assert features["observation.state.pose"]["dimensions"] == [
        {"name": "x", "values": [10.0, 11.0, 12.0]},
        {"name": "y", "values": [10.5, 11.5, 12.5]},
    ]
    assert features["observation.state.gripper"]["dimensions"] == [
        {"name": "dim_0", "values": [0.7, 0.8, 0.9]}
    ]


async def test_media_get_head_ranges_conditionals_and_invalid_ranges(
    viewer: ViewerFixture,
) -> None:
    dataset_id = viewer.dataset_ids["v2"]
    manifest_response = await viewer.client.get(
        f"/api/v1/datasets/{dataset_id}/episodes/0/manifest"
    )
    manifest = manifest_response.json()
    front = next(
        camera
        for camera in manifest["cameras"]
        if camera["feature_key"] == "observation.images.front"
    )
    media_url = front["media_url"]
    expected = viewer.v2_media[0]

    full = await viewer.client.get(media_url)
    assert full.status_code == 200
    assert full.content == expected
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-length"] == str(len(expected))
    assert full.headers["content-type"].startswith("video/mp4")
    assert full.headers["content-encoding"] == "identity"
    assert full.headers["x-content-type-options"] == "nosniff"
    etag = full.headers["etag"]

    head = await viewer.client.head(media_url)
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == str(len(expected))
    assert head.headers["etag"] == etag

    partial = await viewer.client.get(media_url, headers={"Range": "bytes=3-10"})
    assert partial.status_code == 206
    assert partial.content == expected[3:11]
    assert partial.headers["content-range"] == f"bytes 3-10/{len(expected)}"
    assert partial.headers["content-length"] == "8"

    suffix = await viewer.client.get(media_url, headers={"Range": "bytes=-5"})
    assert suffix.status_code == 206
    assert suffix.content == expected[-5:]

    ranged_head = await viewer.client.head(media_url, headers={"Range": "bytes=2-4"})
    assert ranged_head.status_code == 206
    assert ranged_head.content == b""
    assert ranged_head.headers["content-range"] == f"bytes 2-4/{len(expected)}"
    assert ranged_head.headers["content-length"] == "3"

    not_modified = await viewer.client.get(media_url, headers={"If-None-Match": etag})
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == etag

    invalid = await viewer.client.get(media_url, headers={"Range": "bytes=0-1,4-5"})
    assert invalid.status_code == 416
    assert invalid.headers["accept-ranges"] == "bytes"
    assert invalid.headers["content-range"] == f"bytes */{len(expected)}"

    beyond_end = await viewer.client.get(
        media_url, headers={"Range": f"bytes={len(expected)}-"}
    )
    assert beyond_end.status_code == 416
    assert beyond_end.headers["content-range"] == f"bytes */{len(expected)}"


async def test_rescan_and_symlink_escape_return_structured_errors(
    viewer: ViewerFixture,
) -> None:
    outside = viewer.root.parent / "outside-camera.mp4"
    outside.write_bytes(b"must never be served")
    unsafe = viewer.root / "unsafe_dataset"
    _write_json(
        unsafe / "meta" / "info.json",
        {
            "codebase_version": "v2.0",
            "total_episodes": 1,
            "total_frames": 1,
            "fps": 10,
            "chunks_size": 1000,
            "data_path": "data/episode_{episode_index:06d}.parquet",
            "video_path": "videos/{video_key}.mp4",
            "features": {
                "observation.images.camera": {
                    "dtype": "video",
                    "shape": [1, 1, 3],
                    "info": {"video.codec": "h264"},
                }
            },
        },
    )
    _write_jsonl(
        unsafe / "meta" / "episodes.jsonl",
        [{"episode_index": 0, "length": 1}],
    )
    link = unsafe / "videos" / "observation.images.camera.mp4"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)

    rescan = await viewer.client.post("/api/v1/datasets/rescan")
    assert rescan.status_code == 200
    unsafe_item = next(
        item
        for item in rescan.json()["datasets"]
        if item["relative_path"] == "unsafe_dataset"
    )
    manifest = await viewer.client.get(
        f"/api/v1/datasets/{unsafe_item['id']}/episodes/0/manifest"
    )
    assert manifest.status_code == 400
    assert set(manifest.json()) == {"detail"}
    assert str(viewer.root) not in manifest.text
    assert str(outside) not in manifest.text
    assert outside.read_bytes() == b"must never be served"

    # Rescan must discard normalized adapters, not only find new directories.
    v2_info_path = viewer.root / "collection" / "v2_dataset" / "meta" / "info.json"
    v2_info = json.loads(v2_info_path.read_text(encoding="utf-8"))
    v2_info["total_frames"] = 6
    _write_json(v2_info_path, v2_info)
    refreshed = await viewer.client.post("/api/v1/datasets/rescan")
    refreshed_v2 = next(
        item for item in refreshed.json()["datasets"] if item["format"] == "v2"
    )
    assert refreshed_v2["total_frames"] == 6


async def test_packaged_spa_and_openapi_contract(viewer: ViewerFixture) -> None:
    # FileResponse uses AnyIO's worker-thread file API, which the managed test
    # sandbox intentionally blocks. Validate the exact packaged files directly;
    # API responses above already exercise the shared security middleware.
    static_root = Path(server_module.__file__).with_name("static")
    page = (static_root / "index.html").read_text(encoding="utf-8")
    assert "<title>LeRobot Viewer</title>" in page

    script_match = re.search(r'<script[^>]+src="([^"]+)"', page)
    assert script_match is not None
    script = static_root / script_match.group(1).lstrip("/")
    assert script.is_file()
    assert script.stat().st_size > 10_000

    schema = (await viewer.client.get("/openapi.json")).json()
    operation_ids = [
        operation["operationId"]
        for path_item in schema["paths"].values()
        for operation in path_item.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    assert len(operation_ids) == len(set(operation_ids))
