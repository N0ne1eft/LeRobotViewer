import { fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { StateCharts, teleoperationRegions } from "../src/components/StateCharts";
import type { StateTimeline } from "../src/types";

const props = {
  timeline: null,
  loading: true,
  currentTime: 0,
  currentFrame: 0,
  onSeek: () => undefined,
};

describe("state plot density", () => {
  beforeEach(() => window.localStorage.clear());

  it("sets and restores the number of plots per row", () => {
    const first = render(<StateCharts {...props} />);
    const slider = first.getByLabelText("Plots per row") as HTMLInputElement;
    expect(slider.value).toBe("2");

    fireEvent.change(slider, { target: { value: "4" } });
    expect(slider.value).toBe("4");
    expect(
      first.container
        .querySelector<HTMLElement>(".charts-skeleton")
        ?.style.getPropertyValue("--state-plots-per-row"),
    ).toBe("4");
    expect(window.localStorage.getItem("lerobot-viewer.plots-per-row")).toBe("4");

    first.unmount();
    const restored = render(<StateCharts {...props} />);
    expect((restored.getByLabelText("Plots per row") as HTMLInputElement).value).toBe("4");
  });

  it("groups adjacent teleoperated samples into continuous regions", () => {
    const timeline: StateTimeline = {
      timestamps: [0, 0.1, 0.2, 0.3, 0.4, 0.5],
      features: [{
        key: "teleoperated",
        label: "teleoperated",
        dimensions: [{ name: "dim_0", values: [0, 1, 1, 0, 1, 0] }],
      }],
    };
    expect(teleoperationRegions(timeline)).toEqual([
      { startTime: 0.1, endTime: 0.3 },
      { startTime: 0.4, endTime: 0.5 },
    ]);
  });

  it("puts extra feature cards after state and action cards", () => {
    const feature = (key: string): StateTimeline => ({
      timestamps: [],
      features: [{ key, label: key, dimensions: [{ name: "dim_0", values: [] }] }],
    });
    const view = render(<StateCharts {...props} loading={false}
      timeline={feature("observation.state")}
      actionTimeline={feature("action")}
      extraFeatureTimeline={{
        timestamps: [],
        features: [
          { key: "teleoperated", label: "teleoperated", dimensions: [{ name: "dim_0", values: [] }] },
          { key: "weight", label: "weight", dimensions: [{ name: "dim_0", values: [] }] },
        ],
      }} />);

    expect(Array.from(view.container.querySelectorAll("[data-plot-id]"))
      .map((node) => node.getAttribute("data-plot-id"))).toEqual([
        "state:observation.state", "action:action", "extra:teleoperated", "extra:weight",
      ]);
  });
});
