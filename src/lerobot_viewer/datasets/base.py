"""Base adapter and normalized internal records for LeRobot datasets."""

from __future__ import annotations

import itertools
import json
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lerobot_viewer.domain import (
    DatasetFormat,
    DatasetSummary,
    DatasetWarning,
    DebugEvent,
    DebugEventTimeline,
    EpisodeManifest,
    EpisodeNotFoundError,
    EpisodePage,
    EpisodeSummary,
    FeatureDescriptor,
    FeatureKind,
    InvalidDatasetError,
    InvalidPaginationError,
    MediaSource,
    PathOutsideRootError,
    StateFeatureNotFoundError,
    StateTimeline,
    VideoMetadata,
)

if TYPE_CHECKING:
    import pyarrow as pa  # type: ignore[import-untyped]


_NUMERIC_DTYPE = re.compile(
    r"^(?:u?int(?:8|16|32|64)?|b?float(?:16|32|64)?|double|half|long|short)$"
)
_MAX_DEBUG_FILE_BYTES = 32 * 1024 * 1024
_MAX_DEBUG_EVENTS = 100_000
_MAX_EXPANDED_DIMENSION_NAMES = 4096


@dataclass(frozen=True, slots=True)
class VideoReference:
    relative_path: str | None = None
    chunk_index: int | None = None
    file_index: int | None = None
    start_time_seconds: float = 0.0
    end_time_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class EpisodeRecord:
    episode_index: int
    length: int
    tasks: tuple[str, ...] = ()
    data_chunk_index: int | None = None
    data_file_index: int | None = None
    dataset_from_index: int | None = None
    dataset_to_index: int | None = None
    videos: Mapping[str, VideoReference] = field(default_factory=dict)


class DatasetAdapter(ABC):
    """Read-only interface shared by LeRobot V2 and V3 adapters."""

    format: DatasetFormat

    def __init__(
        self,
        *,
        launch_root: Path,
        dataset_path: Path,
        dataset_id: str,
        info: Mapping[str, Any],
    ) -> None:
        self.launch_root = launch_root.resolve(strict=True)
        self.dataset_path = dataset_path.resolve(strict=True)
        self.dataset_id = dataset_id
        self.info = dict(info)
        self._assert_contained(self.dataset_path, self.launch_root)

        try:
            self.fps = float(self.info["fps"])
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidDatasetError(f"Dataset {dataset_id!r} has no valid fps") from exc
        if not math.isfinite(self.fps) or self.fps <= 0:
            raise InvalidDatasetError(f"Dataset {dataset_id!r} has invalid fps {self.fps!r}")

    @staticmethod
    def _assert_contained(candidate: Path, root: Path) -> None:
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise PathOutsideRootError(f"Path {candidate} is outside launch root {root}") from exc

    def resolve_dataset_path(self, relative_path: str, *, must_exist: bool = False) -> Path:
        """Resolve a metadata path without allowing traversal or symlink escape."""

        raw = Path(relative_path)
        if raw.is_absolute():
            raise PathOutsideRootError(f"Dataset path must be relative: {relative_path!r}")
        try:
            candidate = (self.dataset_path / raw).resolve(strict=must_exist)
        except OSError as exc:
            raise InvalidDatasetError(
                f"Dataset path does not exist or is inaccessible: {relative_path!r}"
            ) from exc
        self._assert_contained(candidate, self.dataset_path)
        self._assert_contained(candidate, self.launch_root)
        return candidate

    @cached_property
    def features(self) -> tuple[FeatureDescriptor, ...]:
        raw_features = self.info.get("features")
        if not isinstance(raw_features, Mapping):
            raise InvalidDatasetError(f"Dataset {self.dataset_id!r} has no feature mapping")
        parsed: list[FeatureDescriptor] = []
        for key, raw in raw_features.items():
            feature_key = str(key)
            if not isinstance(raw, Mapping):
                raise InvalidDatasetError(
                    f"Feature {feature_key!r} in dataset {self.dataset_id!r} "
                    "is not a metadata object"
                )
            parsed.append(self._parse_feature(feature_key, raw))
        return tuple(parsed)

    @staticmethod
    def _parse_feature(key: str, raw: Mapping[str, Any]) -> FeatureDescriptor:
        dtype = str(raw.get("dtype", "unknown"))
        raw_shape = raw.get("shape")
        if raw_shape is None:
            shape: tuple[int, ...] = ()
        elif isinstance(raw_shape, Sequence) and not isinstance(
            raw_shape, (str, bytes, bytearray)
        ):
            dimensions: list[int] = []
            for value in raw_shape:
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise InvalidDatasetError(
                        f"Feature {key!r} has an invalid shape dimension {value!r}"
                    )
                dimensions.append(value)
            shape = tuple(dimensions)
        else:
            raise InvalidDatasetError(f"Feature {key!r} has an invalid shape")

        names = _parse_feature_names(key, raw.get("names"), shape)
        kind = classify_feature(key, dtype)
        video = None
        if kind in (FeatureKind.VIDEO, FeatureKind.IMAGE):
            raw_details = raw.get("info")
            details: Mapping[str, Any] = (
                raw_details if isinstance(raw_details, Mapping) else {}
            )
            video = VideoMetadata(
                width=_optional_int(details.get("video.width")),
                height=_optional_int(details.get("video.height")),
                fps=_optional_float(details.get("video.fps")),
                channels=_optional_int(details.get("video.channels")),
                codec=_optional_string(details.get("video.codec")),
                pixel_format=_optional_string(details.get("video.pix_fmt")),
                is_depth_map=bool(details.get("video.is_depth_map", False)),
                has_audio=bool(details.get("has_audio", False)),
            )
        return FeatureDescriptor(
            key=key,
            dtype=dtype,
            shape=shape,
            names=names,
            kind=kind,
            video=video,
        )

    @cached_property
    def summary(self) -> DatasetSummary:
        return DatasetSummary(
            id=self.dataset_id,
            name=self.dataset_path.name,
            relative_path=self.dataset_id,
            format=self.format,
            codebase_version=str(self.info.get("codebase_version", "")),
            robot_type=_optional_string(self.info.get("robot_type")),
            fps=self.fps,
            total_episodes=_required_nonnegative_int(
                self.info.get("total_episodes"), "total_episodes", self.dataset_id
            ),
            total_frames=_required_nonnegative_int(
                self.info.get("total_frames"), "total_frames", self.dataset_id
            ),
            total_tasks=_optional_nonnegative_int(self.info.get("total_tasks"), default=0),
            features=self.features,
        )

    @cached_property
    def _episode_records(self) -> tuple[EpisodeRecord, ...]:
        records = tuple(sorted(self._load_episode_records(), key=lambda item: item.episode_index))
        seen: set[int] = set()
        for record in records:
            if record.episode_index in seen:
                raise InvalidDatasetError(
                    f"Dataset {self.dataset_id!r} contains duplicate episode "
                    f"{record.episode_index}"
                )
            if record.length < 0:
                raise InvalidDatasetError(
                    f"Dataset {self.dataset_id!r} contains a negative episode length"
                )
            seen.add(record.episode_index)
        return records

    @cached_property
    def _record_by_index(self) -> Mapping[int, EpisodeRecord]:
        return {record.episode_index: record for record in self._episode_records}

    @abstractmethod
    def _load_episode_records(self) -> Sequence[EpisodeRecord]:
        raise NotImplementedError

    def episodes(self, *, offset: int = 0, limit: int = 100) -> EpisodePage:
        if offset < 0:
            raise InvalidPaginationError("offset must be non-negative")
        if limit < 1 or limit > 1000:
            raise InvalidPaginationError("limit must be between 1 and 1000")
        records = self._episode_records
        items = tuple(self._episode_summary(record) for record in records[offset : offset + limit])
        return EpisodePage(items=items, total=len(records), offset=offset, limit=limit)

    def episode(self, episode_index: int) -> EpisodeSummary:
        return self._episode_summary(self._get_record(episode_index))

    def _get_record(self, episode_index: int) -> EpisodeRecord:
        try:
            return self._record_by_index[episode_index]
        except KeyError as exc:
            raise EpisodeNotFoundError(
                f"Dataset {self.dataset_id!r} has no episode {episode_index}"
            ) from exc

    def _episode_summary(self, record: EpisodeRecord) -> EpisodeSummary:
        return EpisodeSummary(
            episode_index=record.episode_index,
            length=record.length,
            duration_seconds=record.length / self.fps,
            tasks=record.tasks,
        )

    def manifest(self, episode_index: int) -> EpisodeManifest:
        record = self._get_record(episode_index)
        media, warnings = self._media_sources(record)
        return EpisodeManifest(
            dataset_id=self.dataset_id,
            episode=self._episode_summary(record),
            fps=self.fps,
            media=tuple(media),
            state_features=tuple(
                feature for feature in self.features if feature.kind == FeatureKind.STATE
            ),
            warnings=tuple(warnings),
        )

    @abstractmethod
    def _media_sources(
        self, record: EpisodeRecord
    ) -> tuple[Sequence[MediaSource], Sequence[DatasetWarning]]:
        raise NotImplementedError

    def state_timeline(
        self,
        episode_index: int,
        *,
        feature_keys: Sequence[str] | None = None,
    ) -> StateTimeline:
        record = self._get_record(episode_index)
        state_features = {
            feature.key: feature
            for feature in self.features
            if feature.kind == FeatureKind.STATE
        }
        if feature_keys is None:
            selected = tuple(state_features.values())
        else:
            unknown = [key for key in feature_keys if key not in state_features]
            if unknown:
                raise StateFeatureNotFoundError(
                    f"Unknown state feature(s) for {self.dataset_id!r}: {', '.join(unknown)}"
                )
            selected = tuple(state_features[key] for key in feature_keys)

        table, warnings = self._load_state_table(record, selected)
        from lerobot_viewer.datasets.state import timeline_from_arrow

        return timeline_from_arrow(
            dataset_id=self.dataset_id,
            episode_index=record.episode_index,
            fps=self.fps,
            table=table,
            features=selected,
            warnings=warnings,
        )

    def action_timeline(self, episode_index: int) -> StateTimeline:
        record = self._get_record(episode_index)
        selected = tuple(
            feature for feature in self.features if feature.kind == FeatureKind.ACTION
        )
        table, warnings = self._load_state_table(record, selected)
        from lerobot_viewer.datasets.state import timeline_from_arrow

        return timeline_from_arrow(
            dataset_id=self.dataset_id,
            episode_index=record.episode_index,
            fps=self.fps,
            table=table,
            features=selected,
            warnings=warnings,
        )

    def teleoperation_timeline(self, episode_index: int) -> StateTimeline:
        record = self._get_record(episode_index)
        selected = tuple(
            feature for feature in self.features if feature.kind == FeatureKind.TELEOPERATION
        )
        table, warnings = self._load_state_table(record, selected)
        from lerobot_viewer.datasets.state import timeline_from_arrow

        return timeline_from_arrow(
            dataset_id=self.dataset_id,
            episode_index=record.episode_index,
            fps=self.fps,
            table=table,
            features=selected,
            warnings=warnings,
        )

    def extra_feature_timeline(self, episode_index: int) -> StateTimeline:
        record = self._get_record(episode_index)
        selected = tuple(
            feature
            for feature in self.features
            if feature.kind in (FeatureKind.TELEOPERATION, FeatureKind.OTHER)
            and is_plottable_feature_dtype(feature.dtype)
        )
        table, warnings = self._load_state_table(record, selected)
        from lerobot_viewer.datasets.state import timeline_from_arrow

        return timeline_from_arrow(
            dataset_id=self.dataset_id,
            episode_index=record.episode_index,
            fps=self.fps,
            table=table,
            features=selected,
            warnings=warnings,
        )

    def debug_events(self, episode_index: int) -> DebugEventTimeline:
        """Read optional frame-keyed events from ``meta/debug`` without mutating it."""

        record = self._get_record(episode_index)
        warnings: list[DatasetWarning] = []
        source: Path | None = None
        source_relative: str | None = None
        for relative_path in (
            f"meta/debug/episode-{episode_index:06d}.json",
            f"meta/debug/episode_{episode_index:06d}.json",
            f"meta/debug/episode-{episode_index}.json",
            f"meta/debug/episode_{episode_index}.json",
        ):
            candidate = self.resolve_dataset_path(relative_path)
            if candidate.is_file():
                source = candidate
                source_relative = relative_path
                break

        if source is None:
            return DebugEventTimeline(
                dataset_id=self.dataset_id,
                episode_index=episode_index,
                episode_length=record.length,
            )

        try:
            if source.stat().st_size > _MAX_DEBUG_FILE_BYTES:
                warnings.append(
                    DatasetWarning(
                        code="debug_file_too_large",
                        message="Debug event metadata exceeds the 32 MiB safety limit",
                        path=source_relative,
                    )
                )
                return DebugEventTimeline(
                    dataset_id=self.dataset_id,
                    episode_index=episode_index,
                    episode_length=record.length,
                    warnings=tuple(warnings),
                )
            with source.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(
                DatasetWarning(
                    code="invalid_debug_metadata",
                    message=f"Could not read debug event metadata: {exc}",
                    path=source_relative,
                )
            )
            return DebugEventTimeline(
                dataset_id=self.dataset_id,
                episode_index=episode_index,
                episode_length=record.length,
                warnings=tuple(warnings),
            )

        if not isinstance(payload, Mapping):
            warnings.append(
                DatasetWarning(
                    code="invalid_debug_metadata",
                    message="Debug event metadata is not a JSON object",
                    path=source_relative,
                )
            )
            return DebugEventTimeline(
                dataset_id=self.dataset_id,
                episode_index=episode_index,
                episode_length=record.length,
                warnings=tuple(warnings),
            )

        declared_episode = payload.get("episode_index")
        if (
            isinstance(declared_episode, int)
            and not isinstance(declared_episode, bool)
            and declared_episode != episode_index
        ):
            warnings.append(
                DatasetWarning(
                    code="debug_episode_mismatch",
                    message=(
                        f"Debug metadata declares episode {declared_episode}, "
                        f"expected {episode_index}"
                    ),
                    path=source_relative,
                )
            )

        raw_groups = payload.get("events")
        if not isinstance(raw_groups, Sequence) or isinstance(
            raw_groups, (str, bytes, bytearray)
        ):
            warnings.append(
                DatasetWarning(
                    code="invalid_debug_metadata",
                    message="Debug metadata has no valid events array",
                    path=source_relative,
                )
            )
            return DebugEventTimeline(
                dataset_id=self.dataset_id,
                episode_index=episode_index,
                episode_length=record.length,
                warnings=tuple(warnings),
            )

        parsed: list[tuple[int, str, int | None, int]] = []
        skipped = 0
        clamped = 0
        for group in raw_groups:
            if not isinstance(group, Mapping):
                skipped += 1
                continue
            raw_frame = group.get("frame_index")
            if not isinstance(raw_frame, int) or isinstance(raw_frame, bool) or record.length <= 0:
                skipped += 1
                continue
            frame_index = min(max(raw_frame, 0), record.length - 1)
            if frame_index != raw_frame:
                clamped += 1
            raw_events = group.get("events")
            if not isinstance(raw_events, Sequence) or isinstance(
                raw_events, (str, bytes, bytearray)
            ):
                skipped += 1
                continue
            for raw_event in raw_events:
                if len(parsed) >= _MAX_DEBUG_EVENTS:
                    break
                if not isinstance(raw_event, Mapping):
                    skipped += 1
                    continue
                event_name = raw_event.get("event")
                if not isinstance(event_name, str) or not event_name.strip():
                    skipped += 1
                    continue
                event_name = event_name.strip()
                if len(event_name) > 200:
                    skipped += 1
                    continue
                raw_timestamp = raw_event.get("timestamp_ns")
                timestamp_ns: int | None
                if isinstance(raw_timestamp, int) and not isinstance(raw_timestamp, bool):
                    timestamp_ns = raw_timestamp
                elif isinstance(raw_timestamp, str) and raw_timestamp.isdecimal():
                    timestamp_ns = int(raw_timestamp)
                else:
                    timestamp_ns = None
                parsed.append((frame_index, event_name, timestamp_ns, len(parsed)))
            if len(parsed) >= _MAX_DEBUG_EVENTS:
                break

        if len(parsed) >= _MAX_DEBUG_EVENTS:
            warnings.append(
                DatasetWarning(
                    code="debug_event_limit",
                    message=f"Debug events were limited to {_MAX_DEBUG_EVENTS:,} entries",
                    path=source_relative,
                )
            )
        if skipped:
            warnings.append(
                DatasetWarning(
                    code="invalid_debug_event",
                    message=f"Skipped {skipped} malformed debug event entries",
                    path=source_relative,
                )
            )
        if clamped:
            warnings.append(
                DatasetWarning(
                    code="debug_event_frame_clamped",
                    message=f"Clamped {clamped} debug event frame groups to the episode bounds",
                    path=source_relative,
                )
            )

        first_timestamp = min(
            (timestamp for _frame, _event, timestamp, _order in parsed if timestamp is not None),
            default=None,
        )
        parsed.sort(
            key=lambda item: (
                item[0],
                item[2] if item[2] is not None else 2**63 - 1,
                item[3],
            )
        )
        events = tuple(
            DebugEvent(
                event=event,
                frame_index=frame_index,
                timestamp_ns=timestamp_ns,
                relative_timestamp_seconds=(
                    (timestamp_ns - first_timestamp) / 1_000_000_000
                    if timestamp_ns is not None and first_timestamp is not None
                    else None
                ),
            )
            for frame_index, event, timestamp_ns, _order in parsed
        )
        return DebugEventTimeline(
            dataset_id=self.dataset_id,
            episode_index=episode_index,
            episode_length=record.length,
            events=events,
            warnings=tuple(warnings),
        )

    @abstractmethod
    def _load_state_table(
        self, record: EpisodeRecord, features: Sequence[FeatureDescriptor]
    ) -> tuple[pa.Table, Sequence[DatasetWarning]]:
        raise NotImplementedError

    @staticmethod
    def load_info(path: Path) -> Mapping[str, Any]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidDatasetError(f"Could not read {path}: {exc}") from exc
        if not isinstance(value, Mapping):
            raise InvalidDatasetError(f"Metadata file {path} is not a JSON object")
        return value


def classify_feature(key: str, dtype: str) -> FeatureKind:
    normalized_dtype = dtype.lower()
    if normalized_dtype == "video":
        return FeatureKind.VIDEO
    if normalized_dtype == "image":
        return FeatureKind.IMAGE
    if key == "observation.state" or key.startswith("observation.state."):
        return FeatureKind.STATE if is_numeric_feature_dtype(dtype) else FeatureKind.OTHER
    if key in {"action", "actions", "cmd_actions"} or key.startswith("action."):
        return FeatureKind.ACTION if is_numeric_feature_dtype(dtype) else FeatureKind.OTHER
    if key in {"teleoperated", "teleoperation", "is_teleoperated"}:
        return FeatureKind.TELEOPERATION if is_plottable_feature_dtype(dtype) else FeatureKind.OTHER
    if key in {
        "timestamp",
        "timestep",
        "frame_index",
        "episode_index",
        "index",
        "task_index",
        "is_first",
        "is_last",
        "is_terminal",
    }:
        return FeatureKind.INDEX
    return FeatureKind.OTHER


def is_numeric_feature_dtype(dtype: str) -> bool:
    """Return whether a declared LeRobot dtype is plottable numeric data."""

    normalized = dtype.strip().casefold().rsplit(".", 1)[-1]
    return _NUMERIC_DTYPE.fullmatch(normalized) is not None


def is_plottable_feature_dtype(dtype: str) -> bool:
    normalized = dtype.strip().casefold().rsplit(".", 1)[-1]
    return normalized in {"bool", "boolean"} or is_numeric_feature_dtype(dtype)


def media_source(
    *,
    adapter: DatasetAdapter,
    feature: FeatureDescriptor,
    relative_path: str,
    start_time_seconds: float,
    end_time_seconds: float | None,
) -> MediaSource:
    path = adapter.resolve_dataset_path(relative_path)
    available = path.is_file()
    warning = None
    if not available:
        warning = DatasetWarning(
            code="missing_media",
            message=f"Media file is missing for {feature.key}",
            path=relative_path,
            feature_key=feature.key,
        )
    return MediaSource(
        feature_key=feature.key,
        path=path,
        relative_path=Path(relative_path).as_posix(),
        start_time_seconds=max(0.0, float(start_time_seconds)),
        end_time_seconds=(None if end_time_seconds is None else float(end_time_seconds)),
        codec=(feature.video.codec if feature.video else None),
        container=path.suffix.lower().lstrip(".") or None,
        available=available,
        warning=warning,
    )


def unavailable_media_source(
    *,
    adapter: DatasetAdapter,
    feature: FeatureDescriptor,
    warning: DatasetWarning,
    start_time_seconds: float = 0.0,
    end_time_seconds: float | None = None,
) -> MediaSource:
    """Represent a declared camera that has no resolvable source path.

    ``MediaSource.path`` remains non-optional so consumers do not need two
    independent missing-value checks. The contained dataset directory is a
    never-opened sentinel; every serving/proxy route checks ``available`` first.
    """

    return MediaSource(
        feature_key=feature.key,
        path=adapter.dataset_path,
        relative_path="",
        start_time_seconds=max(0.0, float(start_time_seconds)),
        end_time_seconds=(
            None if end_time_seconds is None else max(0.0, float(end_time_seconds))
        ),
        codec=(feature.video.codec if feature.video else None),
        container=None,
        available=False,
        warning=warning,
    )


def _parse_feature_names(
    key: str, raw_names: Any, shape: tuple[int, ...]
) -> tuple[str, ...]:
    if raw_names is None:
        return ()
    if isinstance(raw_names, Sequence) and not isinstance(
        raw_names, (str, bytes, bytearray)
    ):
        if any(not isinstance(value, str) for value in raw_names):
            raise InvalidDatasetError(f"Feature {key!r} has invalid dimension names")
        return tuple(raw_names)
    if isinstance(raw_names, Mapping):
        axes: list[tuple[str, tuple[str, ...] | None]] = []
        for axis_key, axis_values in raw_names.items():
            if not isinstance(axis_key, str):
                raise InvalidDatasetError(f"Feature {key!r} has invalid dimension names")
            if axis_values is None:
                axes.append((axis_key, None))
            elif isinstance(axis_values, Sequence) and not isinstance(
                axis_values, (str, bytes, bytearray)
            ):
                if any(not isinstance(value, str) for value in axis_values):
                    raise InvalidDatasetError(f"Feature {key!r} has invalid dimension names")
                axes.append((axis_key, tuple(axis_values)))
            else:
                raise InvalidDatasetError(f"Feature {key!r} has invalid dimension names")

        if not axes or all(values is None for _, values in axes):
            return ()
        if len(axes) == 1:
            values = axes[0][1]
            return values if values is not None else ()

        dimension_count = math.prod(shape) if shape else 1
        if len(axes) != len(shape) or dimension_count > _MAX_EXPANDED_DIMENSION_NAMES:
            return ()
        axis_labels: list[tuple[str, ...]] = []
        for (_axis_key, values), size in zip(axes, shape, strict=True):
            if values is None:
                axis_labels.append(tuple(str(index) for index in range(size)))
            elif len(values) == size:
                axis_labels.append(values)
            else:
                return ()
        return tuple(".".join(parts) for parts in itertools.product(*axis_labels))
    raise InvalidDatasetError(f"Feature {key!r} has invalid dimension names")


def _optional_string(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _required_nonnegative_int(value: Any, field_name: str, dataset_id: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise InvalidDatasetError(
            f"Dataset {dataset_id!r} has invalid {field_name}: {value!r}"
        ) from exc
    if number < 0:
        raise InvalidDatasetError(
            f"Dataset {dataset_id!r} has invalid {field_name}: {value!r}"
        )
    return number


def _optional_nonnegative_int(value: Any, *, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default
