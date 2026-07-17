import { useEffect, useRef } from "react";
import { PLAYBACK_RATES } from "../playback";
import type { PlaybackController } from "../hooks/usePlaybackController";
import { Icon } from "./Icon";

function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds)) return "00:00.000";
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds - minutes * 60;
  return `${String(minutes).padStart(2, "0")}:${remainder.toFixed(3).padStart(6, "0")}`;
}

function ControlButton({
  label,
  shortcut,
  onClick,
  children,
  primary = false,
  disabled = false,
}: {
  label: string;
  shortcut?: string;
  onClick: () => void;
  children: React.ReactNode;
  primary?: boolean;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      className={`transport-button ${primary ? "primary" : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={`${label}${shortcut ? ` (${shortcut})` : ""}`}
    >
      {children}
    </button>
  );
}

export function TransportControls({
  controller,
  onHelp,
}: {
  controller: PlaybackController;
  onHelp: () => void;
}) {
  const scrubbing = useRef(false);
  const scrubMode = useRef<"pointer" | "keyboard" | null>(null);
  const latestFrame = useRef(controller.frame);
  const controllerRef = useRef(controller);
  controllerRef.current = controller;
  latestFrame.current = controller.frame;
  const disabled = controller.frameCount <= 0;

  const finishScrub = (frame = latestFrame.current) => {
    if (!scrubbing.current) return;
    scrubbing.current = false;
    scrubMode.current = null;
    latestFrame.current = frame;
    void controller.endScrub(frame);
  };

  useEffect(() => {
    const finishPointerScrub = () => {
      if (!scrubbing.current || scrubMode.current !== "pointer") return;
      scrubbing.current = false;
      scrubMode.current = null;
      void controllerRef.current.endScrub(latestFrame.current);
    };
    window.addEventListener("pointerup", finishPointerScrub);
    window.addEventListener("pointercancel", finishPointerScrub);
    return () => {
      window.removeEventListener("pointerup", finishPointerScrub);
      window.removeEventListener("pointercancel", finishPointerScrub);
      if (scrubbing.current) {
        scrubbing.current = false;
        scrubMode.current = null;
        void controllerRef.current.endScrub(latestFrame.current);
      }
    };
  }, []);

  return (
    <div className="transport" aria-label="Playback controls">
      <div className="timeline-row">
        <span className="time-readout">{formatTime(controller.currentTime)}</span>
        <input
          className="timeline-range"
          type="range"
          min={0}
          max={Math.max(0, controller.frameCount - 1)}
          step={1}
          value={controller.frame}
          disabled={disabled}
          style={{
            "--progress": `${
              controller.frameCount > 1 ? (controller.frame / (controller.frameCount - 1)) * 100 : 0
            }%`,
          } as React.CSSProperties}
          aria-label="Episode position"
          aria-valuetext={`Frame ${controller.frame + 1} of ${controller.frameCount}`}
          onPointerDown={(event) => {
            if (event.pointerType === "mouse" && event.button !== 0) return;
            latestFrame.current = Number(event.currentTarget.value);
            scrubbing.current = true;
            scrubMode.current = "pointer";
            controller.beginScrub();
            event.currentTarget.setPointerCapture?.(event.pointerId);
          }}
          onChange={(event) => {
            latestFrame.current = Number(event.target.value);
            controller.previewFrame(latestFrame.current);
          }}
          onPointerUp={(event) => {
            finishScrub(latestFrame.current);
            if (event.currentTarget.hasPointerCapture?.(event.pointerId))
              event.currentTarget.releasePointerCapture?.(event.pointerId);
          }}
          onPointerCancel={() => finishScrub(latestFrame.current)}
          onLostPointerCapture={() => finishScrub()}
          onBlur={() => finishScrub()}
          onKeyDown={(event) => {
            const rangeKeys = new Set([
              "ArrowLeft",
              "ArrowRight",
              "ArrowUp",
              "ArrowDown",
              "PageUp",
              "PageDown",
              "Home",
              "End",
            ]);
            if (!rangeKeys.has(event.key)) return;
            if (!scrubbing.current) {
              scrubbing.current = true;
              scrubMode.current = "keyboard";
              controller.beginScrub();
            }
          }}
          onKeyUp={(event) => {
            if (scrubMode.current !== "keyboard") return;
            finishScrub(latestFrame.current);
          }}
        />
        <span className="time-readout duration">{formatTime(controller.duration)}</span>
      </div>
      <div className="transport-row">
        <div className="transport-cluster">
          <ControlButton label="Previous frame" shortcut="←" onClick={() => void controller.step(-1)} disabled={disabled}>
            <Icon name="arrow-left" /><span className="frame-mark">1</span>
          </ControlButton>
          <ControlButton label={controller.playing ? "Pause" : "Play"} shortcut="Space" onClick={controller.toggle} primary disabled={disabled}>
            <Icon name={controller.playing ? "pause" : "play"} />
          </ControlButton>
          <ControlButton label="Next frame" shortcut="→" onClick={() => void controller.step(1)} disabled={disabled}>
            <span className="frame-mark">1</span><Icon name="arrow-right" />
          </ControlButton>
        </div>
        <div className="frame-readout">
          <span>FRAME</span>
          <strong>{controller.frameCount ? controller.frame + 1 : 0}</strong>
          <i>/</i>
          <span>{controller.frameCount}</span>
          {controller.seeking && <span className="tiny-loader" />}
        </div>
        <div className="transport-cluster right">
          <label className="speed-control" title="Playback speed ([ and ])">
            <span>Speed</span>
            <select value={controller.rate} onChange={(event) => controller.setRate(Number(event.target.value))} disabled={disabled}>
              {PLAYBACK_RATES.map((rate) => <option value={rate} key={rate}>{rate}×</option>)}
            </select>
          </label>
          <button type="button" className="shortcut-help" onClick={onHelp} title="Keyboard shortcuts (?)">
            <kbd>?</kbd><span>Shortcuts</span>
          </button>
        </div>
      </div>
    </div>
  );
}
