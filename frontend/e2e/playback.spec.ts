import { readFileSync } from "node:fs";
import { expect, test, type Page, type Route } from "@playwright/test";
import { E2E_VIDEO_PATH } from "./global-setup";

const FPS = 30;
const FRAME_COUNT = 240;
const VIDEO_DURATION = FRAME_COUNT / FPS;

function json(route: Route, body: unknown): Promise<void> {
  return route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function installMockDataset(page: Page): Promise<void> {
  const video = readFileSync(E2E_VIDEO_PATH);
  await page.route("**/test-media/frame-timeline.webm*", async (route) => {
    const request = route.request();
    const rawRange = request.headers().range;
    const baseHeaders = {
      "Accept-Ranges": "bytes",
      "Content-Type": "video/webm",
      "Cache-Control": "no-store",
    };
    if (request.method() === "HEAD") {
      await route.fulfill({
        status: 200,
        headers: { ...baseHeaders, "Content-Length": String(video.length) },
      });
      return;
    }
    const match = rawRange?.match(/^bytes=(\d+)-(\d*)$/);
    if (!match) {
      await route.fulfill({ status: 200, headers: baseHeaders, body: video });
      return;
    }
    const start = Number(match[1]);
    const requestedEnd = match[2] ? Number(match[2]) : video.length - 1;
    if (start >= video.length || requestedEnd < start) {
      await route.fulfill({
        status: 416,
        headers: { ...baseHeaders, "Content-Range": `bytes */${video.length}` },
      });
      return;
    }
    const end = Math.min(video.length - 1, requestedEnd);
    const body = video.subarray(start, end + 1);
    await route.fulfill({
      status: 206,
      headers: {
        ...baseHeaders,
        "Content-Length": String(body.length),
        "Content-Range": `bytes ${start}-${end}/${video.length}`,
      },
      body,
    });
  });

  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/config") {
      await json(route, {
        root_name: "Generated E2E corpus",
        read_only: true,
        transcode: "auto",
        encoder: "libx264",
        version: "0.1.0",
      });
      return;
    }
    if (path === "/api/v1/datasets") {
      await json(route, {
        datasets: [
          {
            id: "dataset-e2e",
            name: "generated-sync",
            relative_path: "generated/sync",
            codebase_version: "v3.0",
            format: "v3",
            fps: FPS,
            total_episodes: 1,
            total_frames: FRAME_COUNT,
            camera_count: 2,
            state_feature_count: 1,
            status: "ready",
            warnings: [],
          },
        ],
      });
      return;
    }
    if (path.endsWith("/episodes")) {
      await json(route, {
        items: [
          {
            id: "0",
            episode_index: 0,
            label: "Generated frame timeline",
            length: FRAME_COUNT,
            duration: VIDEO_DURATION,
            tasks: ["verify synchronized playback"],
            status: "ready",
          },
        ],
        offset: 0,
        limit: 100,
        total: 1,
      });
      return;
    }
    if (path.endsWith("/manifest")) {
      const camera = (id: string, label: string) => ({
        id,
        feature_key: `observation.images.${id}`,
        label,
        media_url: `/test-media/frame-timeline.webm?camera=${id}`,
        mime_type: "video/webm",
        codec: "vp9",
        width: 320,
        height: 180,
        fps: FPS,
        frame_count: FRAME_COUNT,
        source_offset: 0,
        source_end: VIDEO_DURATION,
        duration: VIDEO_DURATION,
        status: "ready",
        requires_proxy: false,
        display_only: false,
        kind: "video",
      });
      await json(route, {
        dataset_id: "dataset-e2e",
        episode_id: "0",
        episode_index: 0,
        fps: FPS,
        frame_count: FRAME_COUNT,
        duration: VIDEO_DURATION,
        tasks: ["verify synchronized playback"],
        cameras: [camera("front", "Front"), camera("side", "Side")],
        warnings: [],
      });
      return;
    }
    if (path.endsWith("/state")) {
      const timestamps = Array.from({ length: FRAME_COUNT }, (_, frame) => frame / FPS);
      await json(route, {
        timestamps,
        frame_indices: timestamps.map((_time, frame) => frame),
        features: [
          {
            key: "observation.state.arm",
            label: "arm",
            dimensions: [
              { name: "sin", values: timestamps.map((time) => Math.sin(time)) },
              { name: "cos", values: timestamps.map((time) => Math.cos(time)) },
            ],
          },
        ],
        warnings: [],
      });
      return;
    }
    if (path.endsWith("/events")) {
      await json(route, {
        episode_index: 0,
        episode_length: FRAME_COUNT,
        events: [
          {
            event: "INFERENCE_START",
            frame_index: 0,
            time: 0,
            timestamp_ns: "1784095281869723400",
            relative_timestamp: 0,
          },
          {
            event: "CHUNK_RENEWED",
            frame_index: 60,
            time: 2,
            timestamp_ns: "1784095282081728500",
            relative_timestamp: 0.212,
          },
          {
            event: "CHUNK_EXHAUSTED",
            frame_index: 120,
            time: 4,
            timestamp_ns: "1784095283981728500",
            relative_timestamp: 2.112,
          },
          {
            event: "INFERENCE_START",
            frame_index: 180,
            time: 6,
            timestamp_ns: "1784095285981728500",
            relative_timestamp: 4.112,
          },
        ],
        warnings: [],
      });
      return;
    }
    if (path.endsWith("/actions")) {
      const timestamps = Array.from({ length: FRAME_COUNT }, (_, frame) => frame / FPS);
      await json(route, {
        timestamps,
        frame_indices: timestamps.map((_time, frame) => frame),
        features: [
          {
            key: "action",
            label: "action",
            dimensions: [
              { name: "target_x", values: timestamps.map((time) => Math.sin(time) * 0.5) },
              { name: "target_y", values: timestamps.map((time) => Math.cos(time) * 0.5) },
            ],
          },
        ],
        warnings: [],
      });
      return;
    }
    if (path.endsWith("/teleoperation")) {
      const timestamps = Array.from({ length: FRAME_COUNT }, (_, frame) => frame / FPS);
      await json(route, {
        timestamps,
        frame_indices: timestamps.map((_time, frame) => frame),
        features: [{
          key: "teleoperated",
          label: "teleoperated",
          dimensions: [{
            name: "dim_0",
            values: timestamps.map((_time, frame) =>
              (frame >= 30 && frame < 90) || (frame >= 150 && frame < 180) ? 1 : 0,
            ),
          }],
        }],
        warnings: [],
      });
      return;
    }
    await route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
  });
}

async function videoTimes(page: Page): Promise<number[]> {
  return page.locator("video").evaluateAll((videos) =>
    videos.map((video) => (video as HTMLVideoElement).currentTime),
  );
}

async function installPresentedFrameTracking(page: Page): Promise<void> {
  await page.locator("video").evaluateAll((videos, fps) => {
    const tracked = window as typeof window & { __lerobotPresentedFrames?: number[] };
    tracked.__lerobotPresentedFrames = videos.map(() => 0);
    videos.forEach((node, index) => {
      const video = node as HTMLVideoElement;
      if (typeof video.requestVideoFrameCallback !== "function") return;
      const capture = (_now: DOMHighResTimeStamp, metadata: VideoFrameCallbackMetadata) => {
        tracked.__lerobotPresentedFrames![index] = Math.round(metadata.mediaTime * fps);
        video.requestVideoFrameCallback(capture);
      };
      video.requestVideoFrameCallback(capture);
    });
  }, FPS);
}

async function presentedFrames(page: Page): Promise<number[]> {
  return page.evaluate(() => {
    const tracked = window as typeof window & { __lerobotPresentedFrames?: number[] };
    return tracked.__lerobotPresentedFrames ?? [];
  });
}

async function scrubTo(page: Page, frame: number): Promise<void> {
  const slider = page.getByRole("slider", { name: "Episode position" });
  await slider.dispatchEvent("pointerdown", {
    pointerId: 7,
    pointerType: "mouse",
    button: 0,
    isPrimary: true,
  });
  await slider.evaluate((element, value) => {
    const input = element as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    setter?.call(input, String(value));
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }, frame);
  await slider.dispatchEvent("pointerup", {
    pointerId: 7,
    pointerType: "mouse",
    button: 0,
    isPrimary: true,
  });
  await expect(slider).toHaveValue(String(frame));
  await expect.poll(async () => {
    const times = await videoTimes(page);
    return times.length === 2 && times.every((time) => Math.abs(time - frame / FPS) < 0.055);
  }).toBe(true);
}

test.beforeEach(async ({ page }) => {
  await installMockDataset(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Generated frame timeline" })).toBeVisible();
  await expect(page.locator("video")).toHaveCount(2);
  await expect.poll(async () =>
    page.locator("video").evaluateAll((videos) =>
      videos.every((video) => (video as HTMLVideoElement).readyState >= 2),
    ),
  ).toBe(true);
  await installPresentedFrameTracking(page);
});

test("exact stepping, scrub, and graph seek share one frame cursor", async ({ page }) => {
  await page.getByRole("button", { name: "Next frame" }).click();
  await expect(page.locator(".frame-readout strong")).toHaveText("2");
  await expect.poll(async () =>
    (await videoTimes(page)).every((time) => Math.abs(time - 1 / FPS) < 0.055),
  ).toBe(true);

  await scrubTo(page, 90);
  await expect(page.locator(".frame-readout strong")).toHaveText("91");

  await page.locator(".combined-charts-section").scrollIntoViewIfNeeded();
  const chart = page.locator(".chart-card").first();
  await expect(chart).toBeAttached();
  await chart.scrollIntoViewIfNeeded();
  const plotArea = chart.locator(".u-over");
  await expect(plotArea).toBeVisible();
  const bounds = await plotArea.boundingBox();
  expect(bounds).not.toBeNull();
  await plotArea.click({ position: { x: bounds!.width * 0.6, y: bounds!.height / 2 } });

  await expect.poll(async () => Number(await page.locator(".frame-readout strong").textContent()))
    .toBeGreaterThan(130);
  const displayedFrame = Number(await page.locator(".frame-readout strong").textContent()) - 1;
  await expect.poll(async () =>
    (await videoTimes(page)).every(
      (time) => Math.abs(time - displayedFrame / FPS) < 0.07,
    ),
  ).toBe(true);
  await expect(chart.locator(".u-cursor-x")).toBeVisible();
});

test("debug event markers follow playback and seek to their frame", async ({ page }) => {
  await expect(page.getByRole("heading", { name: "Key events" })).toBeVisible();
  await expect(page.locator(".event-lane")).toHaveCount(3);
  await page
    .getByRole("button", { name: "Chunk Exhausted, frame index 120" })
    .click();
  await expect(page.locator(".frame-readout strong")).toHaveText("121");
  await expect.poll(async () =>
    (await videoTimes(page)).every((time) => Math.abs(time - 4) < 0.055),
  ).toBe(true);
  await expect(page.locator(".event-marker.active")).toHaveCount(1);
  await expect(page.locator(".event-frame-status")).toContainText("At current frame");
  await expect(page.locator(".event-frame-status")).toContainText("Chunk Exhausted");
});

test("image previews auto-pack by target width and persist", async ({ page }) => {
  const slider = page.getByRole("slider", { name: "Image preview width" });
  const tiles = page.locator(".camera-tile");
  await expect(slider).toHaveValue("320");

  await slider.fill("220");
  await expect.poll(async () => {
    const boxes = await tiles.evaluateAll((elements) =>
      elements.map((element) => ({ top: element.getBoundingClientRect().top })),
    );
    return Math.abs(boxes[0].top - boxes[1].top);
  }).toBeLessThan(2);

  const compactWidth = await tiles.first().evaluate((element) => element.clientWidth);
  await slider.fill("640");
  await expect(slider).toHaveValue("640");
  await expect.poll(async () => {
    const boxes = await tiles.evaluateAll((elements) =>
      elements.map((element) => ({ top: element.getBoundingClientRect().top })),
    );
    return boxes[1].top - boxes[0].top;
  }).toBeGreaterThan(10);
  await expect.poll(() => tiles.first().evaluate((element) => element.clientWidth))
    .toBeGreaterThan(compactWidth);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Generated frame timeline" })).toBeVisible();
  await expect(page.getByRole("slider", { name: "Image preview width" })).toHaveValue("640");
});

test("combined plot grid supports density, teleoperation bands, reorder, and sidebars", async ({ page }) => {
  const plotSlider = page.getByRole("slider", { name: "Plots per row" });
  await expect(plotSlider).toHaveValue("2");
  await plotSlider.fill("4");
  await expect(plotSlider).toHaveValue("4");
  await expect(page.locator(".combined-charts-section .charts-grid")).toHaveCSS(
    "grid-template-columns",
    /\S+ \S+ \S+ \S+/,
  );
  await expect(page.getByRole("heading", { name: "State & actions over time" })).toBeVisible();
  await expect(page.locator(".chart-card.action-chart")).toHaveCount(1);
  await expect(page.locator(".teleoperation-legend")).toContainText("2 teleoperation chunks");
  await expect(page.locator(".teleoperation-bands span")).toHaveCount(4);

  const plots = page.locator(".virtual-chart");
  await expect(plots).toHaveCount(2);
  await expect(plots.first()).toHaveAttribute("data-plot-id", "state:observation.state.arm");
  const dataTransfer = await page.evaluateHandle(() => new DataTransfer());
  await plots.first().locator(".drag-handle").dispatchEvent("dragstart", { dataTransfer });
  await plots.nth(1).dispatchEvent("dragenter", { dataTransfer });
  await plots.nth(1).dispatchEvent("drop", { dataTransfer });
  await expect(plots.first()).toHaveAttribute("data-plot-id", "action:action");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("lerobot-viewer.plot-order")))
    .toBe('["action:action","state:observation.state.arm"]');

  const viewerWidth = await page.locator(".viewer-pane").evaluate((element) => element.clientWidth);
  await page.getByRole("button", { name: "Hide sidebars" }).click();
  await expect(page.getByRole("button", { name: "Show sidebars" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(page.getByRole("complementary", { name: "Datasets" })).toBeHidden();
  await expect(page.getByRole("complementary", { name: "Episodes" })).toBeHidden();
  await expect.poll(() => page.locator(".viewer-pane").evaluate((element) => element.clientWidth))
    .toBeGreaterThan(viewerWidth + 400);
  await expect(page.evaluate(() => localStorage.getItem("lerobot-viewer.plot-order")))
    .resolves.toBe('["action:action","state:observation.state.arm"]');

  await page.reload();
  await expect(page.getByRole("heading", { name: "Generated frame timeline" })).toBeVisible();
  await expect(page.getByRole("slider", { name: "Plots per row" })).toHaveValue("4");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("lerobot-viewer.plot-order")))
    .toBe('["action:action","state:observation.state.arm"]');
  await expect(page.locator(".virtual-chart").first()).toHaveAttribute("data-plot-id", "action:action");
  await expect(page.getByRole("button", { name: "Show sidebars" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(page.getByRole("complementary", { name: "Datasets" })).toBeHidden();
});

test("all playback rates advance and synchronized cameras settle within one frame", async ({
  page,
}) => {
  const speed = page.locator(".speed-control select");
  for (const rate of [0.25, 0.5, 1, 1.5, 2, 4]) {
    await scrubTo(page, 15);
    await speed.selectOption(String(rate));
    await expect.poll(async () =>
      page.locator("video").evaluateAll(
        (videos, expectedRate) =>
          videos.every(
            (video) => Math.abs((video as HTMLVideoElement).playbackRate - expectedRate) < 0.001,
          ),
        rate,
      ),
    ).toBe(true);

    const before = (await videoTimes(page))[0];
    const started = Date.now();
    await page.getByRole("button", { name: "Play", exact: true }).click();
    await page.waitForTimeout(700);
    await expect
      .poll(
        async () => {
          const frames = await presentedFrames(page);
          return Math.abs(frames[0] - frames[1]);
        },
        { message: `${rate}x cameras should converge within one frame` },
      )
      .toBeLessThanOrEqual(1);
    await page.getByRole("button", { name: "Pause", exact: true }).click();
    const elapsed = (Date.now() - started) / 1_000;
    const times = await videoTimes(page);
    const advanced = times[0] - before;
    expect(advanced).toBeGreaterThan(rate * elapsed * 0.35);
    expect(advanced).toBeLessThan(rate * elapsed * 1.8 + 1 / FPS);
  }
});
