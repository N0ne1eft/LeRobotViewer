import { fireEvent, render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TransportControls } from "../src/components/TransportControls";
import type { PlaybackController } from "../src/hooks/usePlaybackController";

function controller(): PlaybackController {
  return {
    frame: 4,
    frameCount: 20,
    fps: 10,
    rate: 1,
    playing: false,
    seeking: false,
    currentTime: 0.4,
    duration: 2,
    registerVideo: vi.fn(),
    play: vi.fn(async () => undefined),
    pause: vi.fn(),
    toggle: vi.fn(),
    seekFrame: vi.fn(async () => undefined),
    step: vi.fn(async () => undefined),
    seekSeconds: vi.fn(async () => undefined),
    previewFrame: vi.fn(),
    beginScrub: vi.fn(),
    endScrub: vi.fn(async () => undefined),
    setRate: vi.fn(),
    changeRate: vi.fn(),
  };
}

describe("timeline scrub lifecycle", () => {
  it("starts keyboard scrubbing only for range keys and finalizes on blur", () => {
    const playback = controller();
    const { getByLabelText } = render(
      <TransportControls controller={playback} onHelp={vi.fn()} />,
    );
    const range = getByLabelText("Episode position");

    fireEvent.keyDown(range, { key: "k" });
    expect(playback.beginScrub).not.toHaveBeenCalled();

    fireEvent.keyDown(range, { key: "ArrowRight" });
    expect(playback.beginScrub).toHaveBeenCalledTimes(1);
    fireEvent.change(range, { target: { value: "5" } });
    expect(playback.previewFrame).toHaveBeenCalledWith(5);
    fireEvent.blur(range);
    expect(playback.endScrub).toHaveBeenCalledWith(5);
  });
});
