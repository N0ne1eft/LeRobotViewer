"""Read-only adapter for LeRobot V2/V2.1 datasets."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]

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


class V2DatasetAdapter(DatasetAdapter):
    format = DatasetFormat.V2

    def _load_episode_records(self) -> Sequence[EpisodeRecord]:
        path = self.resolve_dataset_path("meta/episodes.jsonl", must_exist=True)
        records: list[EpisodeRecord] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    raw = json.loads(line)
                    if not isinstance(raw, Mapping):
                        raise InvalidDatasetError(
                            f"{path}:{line_number} is not a JSON object"
                        )
                    video_paths = raw.get("videos")
                    videos = {
                        str(key): VideoReference(relative_path=str(value))
                        for key, value in (
                            video_paths.items() if isinstance(video_paths, Mapping) else ()
                        )
                        if value not in (None, "")
                    }
                    records.append(
                        EpisodeRecord(
                            episode_index=int(raw["episode_index"]),
                            length=int(raw["length"]),
                            tasks=_normalize_tasks(raw.get("tasks")),
                            videos=videos,
                        )
                    )
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, InvalidDatasetError):
                raise
            raise InvalidDatasetError(f"Could not parse V2 episode metadata {path}: {exc}") from exc
        return records

    def _media_sources(
        self, record: EpisodeRecord
    ) -> tuple[Sequence[MediaSource], Sequence[DatasetWarning]]:
        sources: list[MediaSource] = []
        warnings: list[DatasetWarning] = []
        context = self._episode_context(record.episode_index)
        overrides = self.info.get("video_path_by_key")
        overrides = overrides if isinstance(overrides, Mapping) else {}
        generic_template = self.info.get("video_path")

        for feature in self.features:
            if feature.kind not in (FeatureKind.VIDEO, FeatureKind.IMAGE):
                continue
            if feature.kind == FeatureKind.IMAGE:
                data_template = self.info.get("data_path")
                if not isinstance(data_template, str) or not data_template:
                    warning = DatasetWarning(
                        code="missing_data_template",
                        message=(
                            f"Dataset has no data path template for embedded camera "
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
            reference = record.videos.get(feature.key)
            relative_path = reference.relative_path if reference else None
            if not relative_path:
                template = overrides.get(feature.key, generic_template)
                if isinstance(template, str) and template:
                    relative_path = self._format_template(
                        template, {**context, "video_key": feature.key}
                    )
            if not relative_path:
                warning = DatasetWarning(
                    code="missing_media_path",
                    message=f"No media path is defined for {feature.key}",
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
                relative_path=relative_path,
                start_time_seconds=0.0,
                end_time_seconds=record.length / self.fps,
            )
            sources.append(source)
            if source.warning:
                warnings.append(source.warning)
        return sources, warnings

    def _load_state_table(
        self, record: EpisodeRecord, features: Sequence[FeatureDescriptor]
    ) -> tuple[pa.Table, Sequence[DatasetWarning]]:
        relative_path = self._data_relative_path(record)
        path = self.resolve_dataset_path(relative_path, must_exist=True)
        return read_episode_columns(
            path=path,
            episode_index=record.episode_index,
            features=features,
            local_start=0,
            expected_length=record.length,
        )

    def _data_relative_path(self, record: EpisodeRecord) -> str:
        template = self.info.get("data_path")
        if not isinstance(template, str) or not template:
            raise InvalidDatasetError(f"Dataset {self.dataset_id!r} has no V2 data_path")
        return self._format_template(template, self._episode_context(record.episode_index))

    def _episode_context(self, episode_index: int) -> dict[str, int]:
        try:
            chunk_size = int(self.info.get("chunks_size", 1000))
        except (TypeError, ValueError) as exc:
            raise InvalidDatasetError(
                f"Dataset {self.dataset_id!r} has invalid chunks_size"
            ) from exc
        if chunk_size <= 0:
            raise InvalidDatasetError(
                f"Dataset {self.dataset_id!r} has invalid chunks_size {chunk_size}"
            )
        return {
            "episode_index": episode_index,
            "episode_chunk": episode_index // chunk_size,
        }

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
