"""Read-only adapter for LeRobot V3 datasets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from lerobot_viewer.datasets.base import (
    DatasetAdapter,
    EpisodeRecord,
    VideoReference,
    media_source,
    unavailable_media_source,
)
from lerobot_viewer.datasets.state import read_episode_columns
from lerobot_viewer.domain import (
    DatasetFormat,
    DatasetWarning,
    FeatureDescriptor,
    FeatureKind,
    InvalidDatasetError,
    MediaSource,
)

_EPISODE_CORE_COLUMNS = (
    "episode_index",
    "length",
    "data/chunk_index",
    "data/file_index",
    "dataset_from_index",
    "dataset_to_index",
)


class V3DatasetAdapter(DatasetAdapter):
    format = DatasetFormat.V3

    def _load_episode_records(self) -> Sequence[EpisodeRecord]:
        metadata_files = sorted(self.dataset_path.glob("meta/episodes/**/*.parquet"))
        if not metadata_files:
            raise InvalidDatasetError(
                f"Dataset {self.dataset_id!r} has no V3 episode parquet metadata"
            )

        video_keys = tuple(
            feature.key
            for feature in self.features
            if feature.kind in (FeatureKind.VIDEO, FeatureKind.IMAGE)
        )
        records: list[EpisodeRecord] = []
        for path in metadata_files:
            self._assert_contained(path.resolve(strict=True), self.dataset_path)
            try:
                parquet = pq.ParquetFile(path)
                available = set(parquet.schema_arrow.names)
                missing = [column for column in _EPISODE_CORE_COLUMNS if column not in available]
                if missing:
                    raise InvalidDatasetError(
                        f"V3 episode metadata {path} is missing: {', '.join(missing)}"
                    )
                columns = list(_EPISODE_CORE_COLUMNS)
                if "tasks" in available:
                    columns.append("tasks")
                for key in video_keys:
                    for suffix in (
                        "chunk_index",
                        "file_index",
                        "from_timestamp",
                        "to_timestamp",
                    ):
                        column = f"videos/{key}/{suffix}"
                        if column in available:
                            columns.append(column)
                rows = pq.read_table(path, columns=columns).to_pylist()
            except (OSError, pa.ArrowException) as exc:
                raise InvalidDatasetError(
                    f"Could not read V3 episode metadata {path}: {exc}"
                ) from exc

            for row in rows:
                try:
                    videos: dict[str, VideoReference] = {}
                    for key in video_keys:
                        chunk = row.get(f"videos/{key}/chunk_index")
                        file_index = row.get(f"videos/{key}/file_index")
                        if chunk is None or file_index is None:
                            continue
                        start_time = _optional_float(
                            row.get(f"videos/{key}/from_timestamp")
                        )
                        videos[key] = VideoReference(
                            chunk_index=int(chunk),
                            file_index=int(file_index),
                            start_time_seconds=start_time if start_time is not None else 0.0,
                            end_time_seconds=_optional_float(
                                row.get(f"videos/{key}/to_timestamp")
                            ),
                        )
                    records.append(
                        EpisodeRecord(
                            episode_index=int(row["episode_index"]),
                            length=int(row["length"]),
                            tasks=_normalize_tasks(row.get("tasks")),
                            data_chunk_index=int(row["data/chunk_index"]),
                            data_file_index=int(row["data/file_index"]),
                            dataset_from_index=int(row["dataset_from_index"]),
                            dataset_to_index=int(row["dataset_to_index"]),
                            videos=videos,
                        )
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    raise InvalidDatasetError(
                        f"Invalid V3 episode row in {path}: {exc}"
                    ) from exc
        return records

    @cached_property
    def _data_file_starts(self) -> Mapping[tuple[int, int], int]:
        starts: dict[tuple[int, int], int] = {}
        for record in self._episode_records:
            if (
                record.data_chunk_index is None
                or record.data_file_index is None
                or record.dataset_from_index is None
            ):
                continue
            locator = (record.data_chunk_index, record.data_file_index)
            starts[locator] = min(
                starts.get(locator, record.dataset_from_index), record.dataset_from_index
            )
        return starts

    def _media_sources(
        self, record: EpisodeRecord
    ) -> tuple[Sequence[MediaSource], Sequence[DatasetWarning]]:
        sources: list[MediaSource] = []
        warnings: list[DatasetWarning] = []
        template = self.info.get("video_path")

        fallback_reference = next(iter(record.videos.values()), None)
        for feature in self.features:
            if feature.kind not in (FeatureKind.VIDEO, FeatureKind.IMAGE):
                continue
            if feature.kind == FeatureKind.IMAGE:
                data_template = self.info.get("data_path")
                if (
                    not isinstance(data_template, str)
                    or not data_template
                    or record.data_chunk_index is None
                    or record.data_file_index is None
                ):
                    warning = DatasetWarning(
                        code="missing_data_locator",
                        message=(
                            f"No V3 data path/locator is defined for embedded camera "
                            f"{feature.key}"
                        ),
                        feature_key=feature.key,
                    )
                    sources.append(
                        unavailable_media_source(
                            adapter=self,
                            feature=feature,
                            warning=warning,
                            end_time_seconds=record.length / self.fps,
                        )
                    )
                    warnings.append(warning)
                    continue
                source = media_source(
                    adapter=self,
                    feature=feature,
                    relative_path=self._data_relative_path(record),
                    start_time_seconds=0.0,
                    end_time_seconds=record.length / self.fps,
                )
                sources.append(source)
                if source.warning:
                    warnings.append(source.warning)
                continue
            if not isinstance(template, str) or not template:
                reference = record.videos.get(feature.key)
                start_time = reference.start_time_seconds if reference is not None else 0.0
                end_time = reference.end_time_seconds if reference is not None else None
                if end_time is None:
                    end_time = start_time + record.length / self.fps
                warning = DatasetWarning(
                    code="missing_video_template",
                    message=f"Dataset has no video path template for {feature.key}",
                    feature_key=feature.key,
                )
                sources.append(
                    unavailable_media_source(
                        adapter=self,
                        feature=feature,
                        warning=warning,
                        start_time_seconds=start_time,
                        end_time_seconds=end_time,
                    )
                )
                warnings.append(warning)
                continue
            reference = record.videos.get(feature.key)
            if reference is None and fallback_reference is not None:
                reference = fallback_reference
                warnings.append(
                    DatasetWarning(
                        code="inferred_media_locator",
                        message=(
                            f"Episode metadata has no locator for {feature.key}; used another "
                            "camera's locator to check availability"
                        ),
                        feature_key=feature.key,
                    )
                )
            if (
                reference is None
                or reference.chunk_index is None
                or reference.file_index is None
            ):
                warning = DatasetWarning(
                    code="missing_media_path",
                    message=f"No V3 media locator is defined for {feature.key}",
                    feature_key=feature.key,
                )
                sources.append(
                    unavailable_media_source(
                        adapter=self,
                        feature=feature,
                        warning=warning,
                        end_time_seconds=record.length / self.fps,
                    )
                )
                warnings.append(warning)
                continue

            relative_path = self._format_template(
                template,
                {
                    "video_key": feature.key,
                    "chunk_index": reference.chunk_index,
                    "file_index": reference.file_index,
                },
            )
            end_time = reference.end_time_seconds
            if end_time is None:
                end_time = reference.start_time_seconds + record.length / self.fps
            source = media_source(
                adapter=self,
                feature=feature,
                relative_path=relative_path,
                start_time_seconds=reference.start_time_seconds,
                end_time_seconds=end_time,
            )
            sources.append(source)
            if source.warning:
                warnings.append(source.warning)
        return sources, warnings

    def _load_state_table(
        self, record: EpisodeRecord, features: Sequence[FeatureDescriptor]
    ) -> tuple[pa.Table, Sequence[DatasetWarning]]:
        if (
            record.data_chunk_index is None
            or record.data_file_index is None
            or record.dataset_from_index is None
        ):
            raise InvalidDatasetError(
                f"Episode {record.episode_index} has no V3 data locator"
            )
        locator = (record.data_chunk_index, record.data_file_index)
        try:
            file_start = self._data_file_starts[locator]
        except KeyError as exc:
            raise InvalidDatasetError(
                f"Episode {record.episode_index} references unknown data file {locator}"
            ) from exc
        relative_path = self._data_relative_path(record)
        path = self.resolve_dataset_path(relative_path, must_exist=True)
        return read_episode_columns(
            path=path,
            episode_index=record.episode_index,
            features=features,
            local_start=record.dataset_from_index - file_start,
            expected_length=record.length,
        )

    def _data_relative_path(self, record: EpisodeRecord) -> str:
        if record.data_chunk_index is None or record.data_file_index is None:
            raise InvalidDatasetError(
                f"Episode {record.episode_index} has no V3 data locator"
            )
        template = self.info.get("data_path")
        if not isinstance(template, str) or not template:
            raise InvalidDatasetError(f"Dataset {self.dataset_id!r} has no V3 data_path")
        return self._format_template(
            template,
            {
                "chunk_index": record.data_chunk_index,
                "file_index": record.data_file_index,
            },
        )

    def _format_template(self, template: str, context: Mapping[str, Any]) -> str:
        try:
            return template.format(**context)
        except (KeyError, ValueError) as exc:
            raise InvalidDatasetError(
                f"Could not render dataset path template {template!r} for "
                f"{self.dataset_id!r}: {exc}"
            ) from exc


def _normalize_tasks(value: Any) -> tuple[str, ...]:
    if value in (None, ""):
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Sequence):
        return tuple(str(item) for item in value if item not in (None, ""))
    return (str(value),)


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed
