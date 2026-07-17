import { fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CameraGrid } from "../src/components/CameraGrid";

const props = {
  cameras: [],
  datasetId: "dataset",
  episodeId: "0",
  frame: 0,
  fps: 30,
  rate: 1,
  registerVideo: vi.fn(),
};

describe("image preview width", () => {
  beforeEach(() => window.localStorage.clear());

  it("changes the grid's target tile width and restores the saved value", () => {
    const first = render(<CameraGrid {...props} />);
    const slider = first.getByLabelText("Image preview width") as HTMLInputElement;
    expect(slider.value).toBe("320");

    fireEvent.change(slider, { target: { value: "420" } });
    expect(slider.value).toBe("420");
    expect(first.container.querySelector<HTMLElement>(".camera-grid")?.style.getPropertyValue(
      "--camera-preview-width",
    )).toBe("420px");
    expect(window.localStorage.getItem("lerobot-viewer.preview-width")).toBe("420");

    first.unmount();
    const restored = render(<CameraGrid {...props} />);
    expect((restored.getByLabelText("Image preview width") as HTMLInputElement).value).toBe("420");
  });
});
