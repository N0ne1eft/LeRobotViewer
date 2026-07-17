"""Root-scoped, read-only dataset discovery and adapter construction."""

from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from threading import RLock
from typing import Any

from lerobot_viewer.datasets.base import DatasetAdapter
from lerobot_viewer.datasets.v2 import V2DatasetAdapter
from lerobot_viewer.datasets.v3 import V3DatasetAdapter
from lerobot_viewer.domain import (
    DatasetError,
    DatasetNotFoundError,
    DatasetSummary,
    FolderEntry,
    FolderEntryKind,
    FolderListing,
    InvalidDatasetError,
    PathOutsideRootError,
    UnsupportedDatasetVersionError,
)


class DatasetRegistry:
    """Discover datasets beneath one immutable launch root.

    The launch root itself may be a symlink (the sample workspace uses this),
    but it is canonicalized once.  Nested symlinks are never followed during
    recursive discovery, and every explicitly requested path is checked after
    resolution to prevent escaping that canonical root.
    """

    def __init__(self, root: str | Path) -> None:
        try:
            resolved = Path(root).expanduser().resolve(strict=True)
        except OSError as exc:
            raise DatasetNotFoundError(f"Launch path does not exist: {root}") from exc
        if not resolved.is_dir():
            raise DatasetNotFoundError(f"Launch path is not a directory: {resolved}")
        self.root = resolved
        self._cache: dict[str, DatasetAdapter] = {}
        self._lock = RLock()

    def discover(self) -> tuple[DatasetSummary, ...]:
        summaries: list[DatasetSummary] = []
        for directory, child_names, _file_names in os.walk(self.root, followlinks=False):
            current = Path(directory)
            # Never recurse through nested symlinks, even if they happen to
            # point back inside the launch root.
            child_names[:] = sorted(
                name for name in child_names if not (current / name).is_symlink()
            )
            info_path = current / "meta" / "info.json"
            if info_path.is_file():
                dataset_id = self._id_for_path(current)
                # A malformed or unsafe candidate must not make discovery of
                # unrelated sibling datasets fail.
                with suppress(DatasetError):
                    summaries.append(self.open(dataset_id).summary)
                # A dataset's data/videos can contain millions of filesystem
                # entries and cannot contain a nested LeRobot dataset.
                child_names[:] = []
        summaries.sort(key=lambda item: item.relative_path.casefold())
        return tuple(summaries)

    def list_datasets(self) -> tuple[DatasetSummary, ...]:
        return self.discover()

    def browse(self, relative_path: str = ".") -> FolderListing:
        directory = self._resolve_root_relative(relative_path, must_exist=True)
        if not directory.is_dir():
            raise DatasetNotFoundError(f"Not a directory beneath launch root: {relative_path}")

        entries: list[FolderEntry] = []
        try:
            children = sorted(directory.iterdir(), key=lambda path: path.name.casefold())
        except OSError as exc:
            raise DatasetNotFoundError(f"Could not browse {relative_path}: {exc}") from exc

        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            try:
                child_id = self._id_for_path(child.resolve(strict=True))
            except (OSError, PathOutsideRootError):
                continue
            summary = None
            kind = FolderEntryKind.DIRECTORY
            if (child / "meta" / "info.json").is_file():
                try:
                    summary = self.open(child_id).summary
                    kind = FolderEntryKind.DATASET
                except DatasetError:
                    pass
            entries.append(
                FolderEntry(
                    name=child.name,
                    relative_path=child_id,
                    kind=kind,
                    dataset=summary,
                )
            )
        entries.sort(key=lambda item: (item.kind != FolderEntryKind.DATASET, item.name.casefold()))
        return FolderListing(relative_path=self._id_for_path(directory), entries=tuple(entries))

    def open(self, dataset_id: str) -> DatasetAdapter:
        dataset_path = self._resolve_root_relative(dataset_id, must_exist=True)
        if not dataset_path.is_dir():
            raise DatasetNotFoundError(f"Dataset is not a directory: {dataset_id!r}")
        canonical_id = self._id_for_path(dataset_path)
        with self._lock:
            cached = self._cache.get(canonical_id)
            if cached is not None:
                return cached

        info_path = dataset_path / "meta" / "info.json"
        if not info_path.is_file():
            raise DatasetNotFoundError(
                f"Directory {dataset_id!r} does not contain meta/info.json"
            )
        try:
            canonical_info_path = info_path.resolve(strict=True)
            canonical_info_path.relative_to(dataset_path)
            canonical_info_path.relative_to(self.root)
        except OSError as exc:
            raise InvalidDatasetError(
                f"Dataset {canonical_id!r} metadata is inaccessible"
            ) from exc
        except ValueError as exc:
            raise PathOutsideRootError(
                f"Dataset {canonical_id!r} metadata escapes its dataset directory"
            ) from exc

        try:
            info = DatasetAdapter.load_info(canonical_info_path)
            adapter = adapter_for_info(
                launch_root=self.root,
                dataset_path=dataset_path,
                dataset_id=canonical_id,
                info=info,
            )
            # Force inexpensive schema validation before exposing the adapter.
            _ = adapter.summary
        except (TypeError, ValueError, OverflowError) as exc:
            # Normalize Pydantic validation failures and unexpected primitive
            # metadata types into the dataset error hierarchy used by discovery.
            raise InvalidDatasetError(
                f"Dataset {canonical_id!r} contains invalid metadata"
            ) from exc
        with self._lock:
            self._cache[canonical_id] = adapter
        return adapter

    def get(self, dataset_id: str) -> DatasetAdapter:
        return self.open(dataset_id)

    def invalidate(self) -> None:
        """Discard adapters and their cached metadata-derived properties."""

        with self._lock:
            self._cache.clear()

    def rescan(self) -> tuple[DatasetSummary, ...]:
        """Discover from disk after invalidating all stale adapter state."""

        self.invalidate()
        return self.discover()

    def _resolve_root_relative(self, relative_path: str, *, must_exist: bool) -> Path:
        raw = Path(relative_path)
        if raw.is_absolute():
            raise PathOutsideRootError(f"Path must be relative to launch root: {relative_path!r}")
        try:
            candidate = (self.root / raw).resolve(strict=must_exist)
        except OSError as exc:
            raise DatasetNotFoundError(f"Path does not exist: {relative_path!r}") from exc
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise PathOutsideRootError(
                f"Path {relative_path!r} escapes launch root {self.root}"
            ) from exc
        return candidate

    def _id_for_path(self, path: Path) -> str:
        try:
            relative = path.resolve(strict=True).relative_to(self.root)
        except ValueError as exc:
            raise PathOutsideRootError(f"Path {path} escapes launch root {self.root}") from exc
        value = relative.as_posix()
        return value if value else "."


def adapter_for_info(
    *,
    launch_root: Path,
    dataset_path: Path,
    dataset_id: str,
    info: Mapping[str, Any],
) -> DatasetAdapter:
    version = str(info.get("codebase_version", "")).strip().lower()
    adapter_type: type[DatasetAdapter]
    if version == "v2" or version.startswith("v2."):
        adapter_type = V2DatasetAdapter
    elif version == "v3" or version.startswith("v3."):
        adapter_type = V3DatasetAdapter
    else:
        raise UnsupportedDatasetVersionError(
            f"Dataset {dataset_id!r} uses unsupported codebase_version {version!r}"
        )
    return adapter_type(
        launch_root=launch_root,
        dataset_path=dataset_path,
        dataset_id=dataset_id,
        info=info,
    )
