"""Command-line entry point for the local viewer."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from .server import create_app
from .settings import Settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lerobot-viewer",
        description="Browse LeRobot v2/v3 datasets without modifying them.",
    )
    parser.add_argument("root", type=Path, help="Root containing datasets to browse")
    parser.add_argument("--port", type=int, default=8000, help="Loopback port (default: 8000)")
    parser.add_argument("--no-open", action="store_true", help="Do not open a browser")
    parser.add_argument("--cache-dir", type=Path, help="External media proxy cache")
    parser.add_argument(
        "--cache-size-gb", type=float, default=10.0, help="Proxy cache quota (default: 10)"
    )
    parser.add_argument(
        "--transcode",
        choices=("auto", "never", "always"),
        default="auto",
        help="Unsupported-media proxy policy (default: auto)",
    )
    parser.add_argument(
        "--encoder",
        choices=("auto", "h264_nvenc", "libx264"),
        default="auto",
        help="H.264 proxy encoder (default: auto)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings(
            root=args.root,
            port=args.port,
            open_browser=not args.no_open,
            cache_dir=args.cache_dir,
            cache_size_gb=args.cache_size_gb,
            transcode=args.transcode,
            encoder=args.encoder,
        ).validated()
    except (OSError, ValueError) as exc:
        print(f"lerobot-viewer: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    url = f"http://127.0.0.1:{settings.port}"
    if settings.open_browser:
        timer = threading.Timer(0.8, webbrowser.open, args=(url,))
        timer.daemon = True
        timer.start()

    print(f"LeRobot Viewer: {url}")
    print(f"Read-only dataset root: {settings.root}")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=settings.port, workers=1)


if __name__ == "__main__":  # pragma: no cover
    main()
