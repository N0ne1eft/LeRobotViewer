import { spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";

export const E2E_MEDIA_DIR = join(tmpdir(), "lerobot-viewer-playwright-media");
export const E2E_VIDEO_PATH = join(E2E_MEDIA_DIR, "frame-timeline.webm");

export default function globalSetup(): void {
  mkdirSync(E2E_MEDIA_DIR, { recursive: true });
  const result = spawnSync(
    "ffmpeg",
    [
      "-hide_banner",
      "-loglevel",
      "error",
      "-y",
      "-f",
      "lavfi",
      "-i",
      "testsrc2=duration=8:size=320x180:rate=30",
      "-vf",
      "drawtext=text='frame %{n}':x=(w-text_w)/2:y=(h-text_h)/2:fontcolor=white:fontsize=38:box=1:boxcolor=black@0.65",
      "-an",
      "-c:v",
      "libvpx-vp9",
      "-deadline",
      "realtime",
      "-cpu-used",
      "8",
      "-b:v",
      "650k",
      "-g",
      "30",
      "-pix_fmt",
      "yuv420p",
      E2E_VIDEO_PATH,
    ],
    { encoding: "utf-8" },
  );
  if (result.error || result.status !== 0) {
    throw new Error(
      `Could not generate Playwright video: ${result.error?.message ?? result.stderr}`,
    );
  }
}
