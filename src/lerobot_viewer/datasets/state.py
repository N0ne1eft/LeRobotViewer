"""PyArrow helpers for extracting JSON-safe per-episode state timelines."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from lerobot_viewer.domain import (
    DatasetWarning,
    FeatureDescriptor,
    InvalidDatasetError,
    StateTimeline,
    TimelineDimension,
    TimelineFeature,
    json_safe_number,
)


def read_episode_columns(
    *,
    path: Path,
    episode_index: int,
    features: Sequence[FeatureDescriptor],
    local_start: int,
    expected_length: int,
) -> tuple[pa.Table, tuple[DatasetWarning, ...]]:
    """Read selected columns and return exactly one episode where possible.

    V3 stores global dataset offsets in episode metadata.  Adapters translate
    those into ``local_start`` for the selected data file.  The episode-index
    check below protects against stale or mixed metadata and falls back to an
    Arrow filter when the slice does not identify the requested episode.
    """

    parquet = pq.ParquetFile(path)
    schema = parquet.schema_arrow
    available = set(schema.names)
    requested_features = [feature.key for feature in features]
    support_columns = [
        name
        for name in ("timestamp", "frame_index", "episode_index")
        if name in available
    ]
    present_features = [
        key
        for key in requested_features
        if key in available and _is_numeric_arrow_type(schema.field(key).type)
    ]
    columns = support_columns + present_features

    missing_warnings = tuple(
        DatasetWarning(
            code="missing_state_column",
            message=f"State feature {key} is declared but absent from the parquet file",
            path=str(path),
            feature_key=key,
        )
        for key in requested_features
        if key not in available
    )
    non_numeric_warnings = tuple(
        DatasetWarning(
            code="non_numeric_state_column",
            message=f"State feature {key} is nonnumeric in the parquet file and was ignored",
            path=str(path),
            feature_key=key,
        )
        for key in requested_features
        if key in available and not _is_numeric_arrow_type(schema.field(key).type)
    )
    warnings = (*missing_warnings, *non_numeric_warnings)

    if not columns:
        return pa.table({}), warnings

    start = max(0, int(local_start))
    length = max(0, int(expected_length))
    is_packed = (
        "episode_index" in available
        and parquet.metadata.num_rows > length
    )
    if is_packed:
        table, duckdb_warning = _read_packed_with_duckdb(
            path=path,
            columns=columns,
            episode_index=episode_index,
            expected_length=length,
        )
        if table is not None:
            return table, warnings
        if duckdb_warning is not None:
            warnings = (*warnings, duckdb_warning)

    table = pq.read_table(path, columns=columns)
    sliced = table.slice(start, length)

    if "episode_index" in table.column_names:
        values = sliced["episode_index"].to_pylist()
        slice_matches = len(values) == length and all(
            value is not None and int(value) == episode_index for value in values
        )
        if not slice_matches:
            mask = pc.equal(table["episode_index"], pa.scalar(episode_index))
            sliced = table.filter(mask)
    if sliced.num_rows != length:
        raise InvalidDatasetError(
            f"Parquet {path} returned {sliced.num_rows} rows for episode "
            f"{episode_index}; expected {length}"
        )
    return sliced, warnings


def _read_packed_with_duckdb(
    *,
    path: Path,
    columns: Sequence[str],
    episode_index: int,
    expected_length: int,
) -> tuple[pa.Table | None, DatasetWarning | None]:
    """Project/filter a packed shard without materializing it through PyArrow."""

    try:
        import duckdb
    except ImportError:
        return None, DatasetWarning(
            code="duckdb_unavailable",
            message="DuckDB is unavailable; used the higher-memory PyArrow packed-file fallback",
            path=str(path),
        )

    projected = ", ".join(_quote_identifier(column) for column in columns)
    if "frame_index" in columns:
        order_by = ' ORDER BY "frame_index"'
    elif "timestamp" in columns:
        order_by = ' ORDER BY "timestamp"'
    else:
        order_by = ""
    query = (
        f"SELECT {projected} FROM read_parquet(?) "
        f'WHERE "episode_index" = ?{order_by}'
    )
    connection = duckdb.connect(database=":memory:")
    try:
        table = connection.execute(query, [str(path), episode_index]).to_arrow_table()
    except Exception as exc:
        return None, DatasetWarning(
            code="duckdb_read_fallback",
            message=f"DuckDB packed-file read failed; used PyArrow fallback: {exc}",
            path=str(path),
        )
    finally:
        connection.close()

    if table.num_rows != expected_length:
        raise InvalidDatasetError(
            f"Packed parquet {path} returned {table.num_rows} rows for episode "
            f"{episode_index}; expected {expected_length}"
        )
    return table, None


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def timeline_from_arrow(
    *,
    dataset_id: str,
    episode_index: int,
    fps: float,
    table: pa.Table,
    features: Sequence[FeatureDescriptor],
    warnings: Sequence[DatasetWarning] = (),
) -> StateTimeline:
    row_count = table.num_rows
    frame_indices = _frame_indices(table, row_count)
    timestamps = _timestamps(table, frame_indices, fps)
    all_warnings = list(warnings)
    timeline_features: list[TimelineFeature] = []

    for feature in features:
        if feature.key not in table.column_names:
            continue
        if not _is_numeric_arrow_type(table.schema.field(feature.key).type):
            all_warnings.append(
                DatasetWarning(
                    code="non_numeric_state_column",
                    message=(
                        f"State feature {feature.key} is nonnumeric and was ignored"
                    ),
                    feature_key=feature.key,
                )
            )
            continue
        rows = table[feature.key].combine_chunks().to_pylist()
        dimension_count = feature.dimension_count
        normalized: list[list[float | None]] = []
        shape_mismatch = False
        invalid_values = False
        for row in rows:
            values = _flatten_value(row)
            if len(values) != dimension_count:
                shape_mismatch = True
                if len(values) < dimension_count:
                    values.extend([None] * (dimension_count - len(values)))
                else:
                    values = values[:dimension_count]
            parsed_values: list[float | None] = []
            for value in values:
                parsed = float(value) if isinstance(value, bool) else json_safe_number(value)
                if value is not None and parsed is None:
                    invalid_values = True
                parsed_values.append(parsed)
            normalized.append(parsed_values)

        if shape_mismatch:
            all_warnings.append(
                DatasetWarning(
                    code="state_shape_mismatch",
                    message=(
                        f"Observed values for {feature.key} do not always match declared "
                        f"shape {feature.shape}"
                    ),
                    feature_key=feature.key,
                )
            )
        if invalid_values:
            all_warnings.append(
                DatasetWarning(
                    code="invalid_state_value",
                    message=(
                        f"State feature {feature.key} contains nonnumeric or nonfinite "
                        "values; those samples were ignored"
                    ),
                    feature_key=feature.key,
                )
            )

        dimensions = tuple(
            TimelineDimension(
                name=name,
                values=tuple(row[index] for row in normalized),
            )
            for index, name in enumerate(feature.dimension_names)
        )
        timeline_features.append(
            TimelineFeature(feature_key=feature.key, dimensions=dimensions)
        )

    return StateTimeline(
        dataset_id=dataset_id,
        episode_index=episode_index,
        timestamps=timestamps,
        frame_indices=frame_indices,
        features=tuple(timeline_features),
        warnings=tuple(all_warnings),
    )


def _frame_indices(table: pa.Table, row_count: int) -> tuple[int, ...]:
    if "frame_index" not in table.column_names:
        return tuple(range(row_count))
    result: list[int] = []
    for fallback, value in enumerate(table["frame_index"].combine_chunks().to_pylist()):
        try:
            result.append(int(value))
        except (TypeError, ValueError, OverflowError):
            result.append(fallback)
    return tuple(result)


def _timestamps(
    table: pa.Table, frame_indices: tuple[int, ...], fps: float
) -> tuple[float, ...]:
    fallback = _timestamps_from_frames(frame_indices, fps)
    if "timestamp" not in table.column_names:
        return fallback
    parsed = tuple(
        json_safe_number(value)
        for value in table["timestamp"].combine_chunks().to_pylist()
    )
    if not parsed:
        return ()
    if any(value is None for value in parsed):
        return fallback
    finite = tuple(float(value) for value in parsed if value is not None)
    if any(
        current < previous
        for previous, current in zip(finite, finite[1:], strict=False)
    ):
        return fallback
    first = finite[0]
    return tuple(value - first for value in finite)


def _timestamps_from_frames(frame_indices: tuple[int, ...], fps: float) -> tuple[float, ...]:
    if not frame_indices:
        return ()
    if any(
        current < previous
        for previous, current in zip(frame_indices, frame_indices[1:], strict=False)
    ):
        return tuple(index / fps for index in range(len(frame_indices)))
    first = frame_indices[0]
    return tuple((frame - first) / fps for frame in frame_indices)


def _flatten_value(value: Any) -> list[Any]:
    if value is None:
        return [None]
    if isinstance(value, (list, tuple)):
        result: list[Any] = []
        for item in value:
            if isinstance(item, (list, tuple)):
                result.extend(_flatten_value(item))
            else:
                result.append(item)
        return result
    return [value]


def _is_numeric_arrow_type(data_type: pa.DataType) -> bool:
    """Accept numeric scalars and arbitrarily nested Arrow list values."""

    current = data_type
    while (
        pa.types.is_list(current)
        or pa.types.is_large_list(current)
        or pa.types.is_fixed_size_list(current)
    ):
        current = current.value_type
    return bool(
        pa.types.is_integer(current)
        or pa.types.is_floating(current)
        or pa.types.is_decimal(current)
        or pa.types.is_boolean(current)
    )
