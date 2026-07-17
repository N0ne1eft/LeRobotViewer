"""Public HTTP API models.

Internal filesystem-bearing domain models are intentionally not returned by
FastAPI.  These DTOs are also the source of the generated frontend OpenAPI
types.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ConfigResponse(BaseModel):
    root_name: str
    read_only: Literal[True] = True
    transcode: Literal["auto", "never", "always"]
    encoder: str
    version: str


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class DatasetItem(BaseModel):
    id: str
    name: str
    relative_path: str
    codebase_version: str
    format: Literal["v2", "v3"]
    robot_type: str | None = None
    fps: float
    total_episodes: int
    total_frames: int
    camera_count: int
    state_feature_count: int
    status: Literal["ready", "partial", "error"]
    warnings: list[str] = Field(default_factory=list)


class DatasetListResponse(BaseModel):
    datasets: list[DatasetItem]


class EpisodeItem(BaseModel):
    id: str
    episode_index: int
    label: str
    length: int
    duration: float
    tasks: list[str]
    status: Literal["ready", "partial", "error"] = "ready"


class EpisodePageResponse(BaseModel):
    items: list[EpisodeItem]
    offset: int
    limit: int
    total: int


class MediaItem(BaseModel):
    id: str
    feature_key: str
    label: str
    media_url: str | None
    mime_type: str
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    frame_count: int | None = None
    source_offset: float = 0
    source_end: float | None = None
    duration: float | None = None
    status: Literal["ready", "missing", "unsupported", "error"]
    error: str | None = None
    requires_proxy: bool = False
    display_only: bool = False
    kind: Literal["video", "image_sequence"] = "video"


class ManifestResponse(BaseModel):
    dataset_id: str
    episode_id: str
    episode_index: int
    fps: float
    frame_count: int
    duration: float
    tasks: list[str]
    cameras: list[MediaItem]
    warnings: list[str]


class StateDimensionResponse(BaseModel):
    name: str
    values: list[float | None]


class StateFeatureResponse(BaseModel):
    key: str
    label: str
    dimensions: list[StateDimensionResponse]


class StateTimelineResponse(BaseModel):
    timestamps: list[float]
    frame_indices: list[int]
    features: list[StateFeatureResponse]
    warnings: list[str]


class DebugEventResponse(BaseModel):
    event: str
    frame_index: int
    time: float
    timestamp_ns: str | None = None
    relative_timestamp: float | None = None


class DebugEventTimelineResponse(BaseModel):
    episode_index: int
    episode_length: int
    events: list[DebugEventResponse]
    warnings: list[str]


class ProxyRequest(BaseModel):
    dataset_id: str
    episode_id: int | str
    media_id: str


class ProxyResponse(BaseModel):
    id: str
    status: Literal["queued", "probing", "running", "ready", "failed"]
    progress: float
    url: str | None = None
    error: str | None = None
    encoder: str | None = None
