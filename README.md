# LeRobot Viewer

A fast, read-only local browser for LeRobot v2 and v3 datasets. It combines a
Python/FastAPI server with a React client, streams browser-compatible media with
HTTP byte ranges, and creates optional H.264 display proxies outside the dataset
when a camera codec is not supported by the browser.

## Safety

The launch root is treated as immutable:

- dataset files are opened only for reading;
- paths referenced by metadata must remain inside the canonical launch root;
- proxies and temporary files are stored in the platform cache directory;
- a cache directory inside the dataset root is rejected;
- no LeRobot conversion, repair, or write APIs are used.

## Install and run

Python 3.10+ and FFmpeg/ffprobe are required. Node 22 is required only when
building the frontend from source; it is not needed by an installed wheel.

Run the tagged release directly from GitHub with `uvx`:

```bash
uvx \
  --from "git+https://github.com/N0ne1eft/LeRobotViewer.git@v0.1.0" \
  lerobot-viewer /path/containing/datasets
```

To install and run from a source checkout:

```bash
uv sync --extra dev
cd frontend
npm ci
npm run build
cd ..
uv run lerobot-viewer /path/containing/datasets
```

The server binds to `127.0.0.1` and opens `http://127.0.0.1:8000` by default.

```text
lerobot-viewer ROOT [--port 8000] [--no-open]
  [--cache-dir PATH] [--cache-size-gb 10]
  [--transcode auto|never|always]
  [--encoder auto|h264_nvenc|libx264]
```

For this workspace, the reference corpus can be opened with:

```bash
uv run lerobot-viewer datasets
```

## Development

Run the API and Vite development server separately:

```bash
uv run lerobot-viewer datasets --no-open
cd frontend
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8000`. Run the test suites with:

```bash
uv run pytest
uv run ruff check .
cd frontend && npm test
```

The real-browser synchronization suite generates an eight-second numbered VP9
fixture with FFmpeg, then runs against headless Chromium:

```bash
cd frontend
npm run test:e2e:install
npm run build
npm run test:e2e
```

## Playback shortcuts

| Key | Action |
| --- | --- |
| `Space` / `K` | Play or pause |
| `Left` / `Right` | Previous or next frame |
| `Shift+Left` / `Shift+Right` | Seek one second |
| `J` / `L` | Seek five seconds |
| `[` / `]` | Decrease or increase playback speed |
| `1` | Reset to 1× |
| `Home` / `End` | First or last frame |
| `PageUp` / `PageDown` | Previous or next episode |
| `F` | Fullscreen the active camera grid |
| `?` | Show all shortcuts |

Keyboard controls are disabled while typing in a field.

## Architecture

V2 and V3 metadata are normalized behind format adapters. DuckDB performs
projected Parquet reads, FFmpeg handles media probing and proxy generation, and
the browser's native video elements remain on the decode path. The first
available camera drives a shared, frame-indexed timeline; every other camera and
state plot follows that clock.

Python + React is intentional here. DuckDB, PyArrow, NumPy, FFmpeg, and browser
video decoding already execute in native code, while a local filesystem server
is required regardless of whether the UI uses WASM. Rust/WASM would add a second
runtime boundary without improving browser codec support or removing the server;
it is better reserved for a future measured CPU hotspot.

The checked-in frontend contract is generated from FastAPI's OpenAPI schema:

```bash
# With the API running on its default port:
cd frontend
npm run generate:api
```
