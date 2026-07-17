"""Shared domain models for the read-only LeRobot dataset viewer.

The filesystem paths in these models are server-side paths.  They are produced
only after containment checks against the configured launch root; callers
should still expose media through an authenticated/validated HTTP endpoint
rather than returning raw paths to an untrusted client.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict


class FrozenModel(BaseModel):
    """Base class used for immutable values shared across request handlers."""

    model_config = ConfigDict(frozen=True)


class DatasetFormat(str, Enum):
    V2 = "v2"
    V3 = "v3"


class FeatureKind(str, Enum):
    VIDEO = "video"
    IMAGE = "image"
    STATE = "state"
    ACTION = "action"
    TELEOPERATION = "teleoperation"
    INDEX = "index"
    OTHER = "other"


class FolderEntryKind(str, Enum):
    DIRECTORY = "directory"
    DATASET = "dataset"


class DatasetWarning(FrozenModel):
    code: str
    message: str
    path: str | None = None
    feature_key: str | None = None


class VideoMetadata(FrozenModel):
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    channels: int | None = None
    codec: str | None = None
    pixel_format: str | None = None
    is_depth_map: bool = False
    has_audio: bool = False


class FeatureDescriptor(FrozenModel):
    key: str
    dtype: str
    shape: tuple[int, ...] = ()
    names: tuple[str, ...] = ()
    kind: FeatureKind
    video: VideoMetadata | None = None

    @property
    def dimension_count(self) -> int:
        if not self.shape:
            return 1
        count = 1
        for size in self.shape:
            count *= size
        return count

    @property
    def dimension_names(self) -> tuple[str, ...]:
        if len(self.names) == self.dimension_count:
            return self.names
        return tuple(f"dim_{index}" for index in range(self.dimension_count))


class DatasetSummary(FrozenModel):
    id: str
    name: str
    relative_path: str
    format: DatasetFormat
    codebase_version: str
    robot_type: str | None = None
    fps: float
    total_episodes: int
    total_frames: int
    total_tasks: int = 0
    features: tuple[FeatureDescriptor, ...] = ()
    warnings: tuple[DatasetWarning, ...] = ()

    @property
    def video_features(self) -> tuple[FeatureDescriptor, ...]:
        return tuple(
            feature
            for feature in self.features
            if feature.kind in (FeatureKind.VIDEO, FeatureKind.IMAGE)
        )

    @property
    def state_features(self) -> tuple[FeatureDescriptor, ...]:
        return tuple(feature for feature in self.features if feature.kind == FeatureKind.STATE)


class FolderEntry(FrozenModel):
    name: str
    relative_path: str
    kind: FolderEntryKind
    dataset: DatasetSummary | None = None


class FolderListing(FrozenModel):
    relative_path: str
    entries: tuple[FolderEntry, ...] = ()


class EpisodeSummary(FrozenModel):
    episode_index: int
    length: int
    duration_seconds: float
    tasks: tuple[str, ...] = ()


class EpisodePage(FrozenModel):
    items: tuple[EpisodeSummary, ...]
    total: int
    offset: int
    limit: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


class MediaSource(FrozenModel):
    feature_key: str
    path: Path
    relative_path: str
    start_time_seconds: float = 0.0
    end_time_seconds: float | None = None
    codec: str | None = None
    container: str | None = None
    available: bool = True
    warning: DatasetWarning | None = None


class EpisodeManifest(FrozenModel):
    dataset_id: str
    episode: EpisodeSummary
    fps: float
    media: tuple[MediaSource, ...]
    state_features: tuple[FeatureDescriptor, ...]
    warnings: tuple[DatasetWarning, ...] = ()


class TimelineDimension(FrozenModel):
    name: str
    values: tuple[float | None, ...]


class TimelineFeature(FrozenModel):
    feature_key: str
    dimensions: tuple[TimelineDimension, ...]


class StateTimeline(FrozenModel):
    dataset_id: str
    episode_index: int
    timestamps: tuple[float, ...]
    frame_indices: tuple[int, ...]
    features: tuple[TimelineFeature, ...]
    warnings: tuple[DatasetWarning, ...] = ()


class DebugEvent(FrozenModel):
    event: str
    frame_index: int
    timestamp_ns: int | None = None
    relative_timestamp_seconds: float | None = None


class DebugEventTimeline(FrozenModel):
    dataset_id: str
    episode_index: int
    episode_length: int
    events: tuple[DebugEvent, ...] = ()
    warnings: tuple[DatasetWarning, ...] = ()


class DatasetError(RuntimeError):
    """Base class for dataset discovery and loading errors."""


class DatasetNotFoundError(DatasetError):
    pass


class InvalidDatasetError(DatasetError):
    pass


class UnsupportedDatasetVersionError(InvalidDatasetError):
    pass


class PathOutsideRootError(DatasetError):
    pass


class EpisodeNotFoundError(DatasetError):
    pass


class InvalidPaginationError(DatasetError):
    pass


class StateFeatureNotFoundError(DatasetError):
    pass


def json_safe_number(value: Any) -> float | None:
    """Convert a scalar to a finite JSON number, preserving missing values."""

    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    # Avoid importing NumPy in the domain layer and keep JSON strict.
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number
