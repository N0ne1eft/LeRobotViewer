import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../src/api";

afterEach(() => vi.restoreAllMocks());

function json(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

describe("API boundary normalization", () => {
  it("accepts discovery envelopes while preserving opaque ids", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({
        datasets: [
          {
            dataset_id: "opaque-7f2",
            name: "pick-cube",
            relative_path: "lab/day-1/pick-cube",
            codebase_version: "v3.0",
            total_episodes: 42,
          },
        ],
      }),
    );
    const datasets = await api.listDatasets();
    expect(datasets[0]).toMatchObject({
      id: "opaque-7f2",
      relativePath: "lab/day-1/pick-cube",
      version: "v3.0",
      episodeCount: 42,
    });
  });

  it("normalizes shared V3 camera offsets", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({
        dataset_id: "dataset",
        episode_index: 4,
        fps: 30,
        frame_count: 90,
        media: [
          {
            media_id: "front",
            key: "observation.images.front",
            media_url: "/api/v1/media/front",
            from_timestamp: 12.5,
            to_timestamp: 15.5,
            codec_name: "h264",
          },
        ],
      }),
    );
    const manifest = await api.getManifest("dataset", 4);
    expect(manifest.duration).toBe(3);
    expect(manifest.cameras[0]).toMatchObject({
      id: "front",
      sourceOffset: 12.5,
      sourceEnd: 15.5,
      codec: "h264",
    });
  });

  it("normalizes state feature maps into column-major dimensions", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({
        timestamps: [0, 0.1],
        features: {
          "observation.state.arm": {
            dimensions: {
              shoulder: [1, 2],
              elbow: [3, null],
            },
          },
        },
      }),
    );
    const timeline = await api.getState("dataset", 0);
    expect(timeline.features[0].dimensions).toEqual([
      { name: "shoulder", values: [1, 2] },
      { name: "elbow", values: [3, null] },
    ]);
  });

  it("normalizes frame-keyed debug events without losing nanosecond timestamps", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({
        episode_index: 3,
        episode_length: 90,
        events: [
          {
            event: "CHUNK_RENEWED",
            frame_index: 28,
            time: 0.933,
            timestamp_ns: "1784095282081728500",
            relative_timestamp: 0.212,
          },
        ],
        warnings: [],
      }),
    );
    const timeline = await api.getEvents("dataset", 3);
    expect(timeline).toEqual({
      episodeIndex: 3,
      episodeLength: 90,
      events: [
        {
          event: "CHUNK_RENEWED",
          frameIndex: 28,
          time: 0.933,
          timestampNs: "1784095282081728500",
          relativeTimestamp: 0.212,
        },
      ],
      warnings: [],
    });
  });
});
