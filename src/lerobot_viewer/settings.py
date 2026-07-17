"""Validated runtime configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from platformdirs import user_cache_path

TranscodeMode = Literal["auto", "never", "always"]
EncoderMode = Literal["auto", "h264_nvenc", "libx264"]


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class Settings:
    root: Path
    port: int = 8000
    open_browser: bool = True
    cache_dir: Path | None = None
    cache_size_gb: float = 10.0
    transcode: TranscodeMode = "auto"
    encoder: EncoderMode = "auto"

    def validated(self) -> Settings:
        root = self.root.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Dataset root is not a directory: {root}")
        if not 1 <= self.port <= 65535:
            raise ValueError("Port must be between 1 and 65535")
        if self.cache_size_gb <= 0:
            raise ValueError("Cache size must be positive")
        cache = (self.cache_dir or user_cache_path("lerobot-viewer") / "media").expanduser()
        cache = cache.resolve(strict=False)
        if cache == root or _is_relative_to(cache, root):
            raise ValueError("The cache directory must be outside the dataset root")
        return Settings(
            root=root,
            port=self.port,
            open_browser=self.open_browser,
            cache_dir=cache,
            cache_size_gb=self.cache_size_gb,
            transcode=self.transcode,
            encoder=self.encoder,
        )
