import { describe, expect, it } from "vitest";
import {
  boundedTargetMediaTime,
  clampFrame,
  driftCorrection,
  frameToTime,
  initialPlaybackState,
  playbackReducer,
  resolveShortcut,
  targetMediaTime,
  timeToFrame,
} from "../src/playback";

describe("frame timeline", () => {
  it("clamps frame indices to the episode", () => {
    expect(clampFrame(-4, 20)).toBe(0);
    expect(clampFrame(7.6, 20)).toBe(8);
    expect(clampFrame(200, 20)).toBe(19);
    expect(clampFrame(2, 0)).toBe(0);
  });

  it("maps frames and timestamps without global shard offsets", () => {
    expect(frameToTime(15, 30)).toBe(0.5);
    expect(timeToFrame(0.5, 30, 100)).toBe(15);
    expect(targetMediaTime(15, 30, 12.25)).toBe(12.75);
    expect(targetMediaTime(15, 30, 0)).toBe(0.5);
  });

  it("never seeks beyond the last frame of a bounded camera segment", () => {
    expect(boundedTargetMediaTime(300, 30, 12.5, 15.5)).toBeCloseTo(15.5 - 1 / 30);
    expect(boundedTargetMediaTime(15, 30, 12.5, 15.5)).toBe(13);
    expect(boundedTargetMediaTime(300, 30, 0)).toBe(10);
  });

  it("resets playback when an episode changes", () => {
    const active = { ...initialPlaybackState, frame: 10, playing: true, rate: 2 };
    expect(playbackReducer(active, { type: "reset", frameCount: 120, fps: 60 })).toEqual({
      ...initialPlaybackState,
      frameCount: 120,
      fps: 60,
    });
  });
});

describe("camera drift correction", () => {
  it("does nothing inside one frame", () => {
    expect(driftCorrection(0.02, 30)).toEqual({ kind: "none", rateScale: 1 });
  });

  it("gently changes a slave's rate between one and three frames", () => {
    expect(driftCorrection(0.05, 30)).toEqual({ kind: "gentle", rateScale: 0.96 });
    expect(driftCorrection(-0.05, 30)).toEqual({ kind: "gentle", rateScale: 1.04 });
  });

  it("hard seeks when drift exceeds three frames", () => {
    expect(driftCorrection(0.11, 30)).toEqual({ kind: "seek", rateScale: 1 });
  });
});

describe("keyboard shortcuts", () => {
  it("maps exact frame and time controls", () => {
    expect(resolveShortcut({ key: "ArrowLeft", shiftKey: false })).toBe("previous-frame");
    expect(resolveShortcut({ key: "ArrowLeft", shiftKey: true })).toBe("previous-second");
    expect(resolveShortcut({ key: "L", shiftKey: false })).toBe("forward-five");
    expect(resolveShortcut({ key: "]", shiftKey: false })).toBe("faster");
    expect(resolveShortcut({ key: "PageDown", shiftKey: false })).toBe("next-episode");
    expect(resolveShortcut({ key: "x", shiftKey: false })).toBeNull();
  });

  it("does not hijack browser or application modifier shortcuts", () => {
    expect(resolveShortcut({ key: "k", shiftKey: false, ctrlKey: true })).toBeNull();
    expect(resolveShortcut({ key: "l", shiftKey: false, metaKey: true })).toBeNull();
    expect(resolveShortcut({ key: "ArrowRight", shiftKey: true, altKey: true })).toBeNull();
    expect(resolveShortcut({ key: "K", shiftKey: true })).toBeNull();
    expect(resolveShortcut({ key: "ArrowRight", shiftKey: true })).toBe("next-second");
    expect(resolveShortcut({ key: "?", shiftKey: true })).toBe("help");
  });
});
