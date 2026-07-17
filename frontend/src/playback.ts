export const PLAYBACK_RATES = [0.25, 0.5, 1, 1.5, 2, 4] as const;

export interface PlaybackState {
  frame: number;
  frameCount: number;
  fps: number;
  rate: number;
  playing: boolean;
  seeking: boolean;
}

export type PlaybackAction =
  | { type: "reset"; frameCount: number; fps: number }
  | { type: "frame"; frame: number }
  | { type: "rate"; rate: number }
  | { type: "playing"; playing: boolean }
  | { type: "seeking"; seeking: boolean };

export type ShortcutAction =
  | "toggle"
  | "previous-frame"
  | "next-frame"
  | "previous-second"
  | "next-second"
  | "back-five"
  | "forward-five"
  | "slower"
  | "faster"
  | "normal-speed"
  | "first-frame"
  | "last-frame"
  | "previous-episode"
  | "next-episode"
  | "fullscreen"
  | "help";

export const initialPlaybackState: PlaybackState = {
  frame: 0,
  frameCount: 0,
  fps: 30,
  rate: 1,
  playing: false,
  seeking: false,
};

export function clampFrame(frame: number, frameCount: number): number {
  if (frameCount <= 0) return 0;
  return Math.max(0, Math.min(frameCount - 1, Math.round(frame)));
}

export function frameToTime(frame: number, fps: number): number {
  return fps > 0 ? Math.max(0, frame) / fps : 0;
}

export function timeToFrame(time: number, fps: number, frameCount: number): number {
  return clampFrame(Math.round(Math.max(0, time) * fps), frameCount);
}

export function targetMediaTime(frame: number, fps: number, sourceOffset = 0): number {
  return sourceOffset + frameToTime(frame, fps);
}

export function boundedTargetMediaTime(
  frame: number,
  fps: number,
  sourceOffset = 0,
  sourceEnd?: number,
): number {
  const target = targetMediaTime(frame, fps, sourceOffset);
  if (sourceEnd === undefined || !Number.isFinite(sourceEnd)) return target;
  const lastFrame = Math.max(sourceOffset, sourceEnd - 1 / Math.max(fps, 0.001));
  return Math.min(target, lastFrame);
}

export function driftCorrection(
  driftSeconds: number,
  fps: number,
): { kind: "none" | "gentle" | "seek"; rateScale: number } {
  const frame = 1 / Math.max(fps, 0.001);
  const absoluteDrift = Math.abs(driftSeconds);
  if (absoluteDrift > frame * 3) return { kind: "seek", rateScale: 1 };
  if (absoluteDrift > frame)
    return { kind: "gentle", rateScale: driftSeconds > 0 ? 0.96 : 1.04 };
  return { kind: "none", rateScale: 1 };
}

export function playbackReducer(state: PlaybackState, action: PlaybackAction): PlaybackState {
  switch (action.type) {
    case "reset":
      return {
        ...initialPlaybackState,
        frameCount: Math.max(0, Math.trunc(action.frameCount)),
        fps: Math.max(0.001, action.fps),
      };
    case "frame":
      return { ...state, frame: clampFrame(action.frame, state.frameCount) };
    case "rate":
      return { ...state, rate: PLAYBACK_RATES.includes(action.rate as never) ? action.rate : 1 };
    case "playing":
      return { ...state, playing: action.playing };
    case "seeking":
      return { ...state, seeking: action.seeking };
    default:
      return state;
  }
}

export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target.tagName === "INPUT" ||
    target.tagName === "TEXTAREA" ||
    target.tagName === "SELECT"
  );
}

export function resolveShortcut(
  event: Pick<KeyboardEvent, "key" | "shiftKey"> &
    Partial<Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey">>,
): ShortcutAction | null {
  if (event.ctrlKey || event.metaKey || event.altKey) return null;
  const key = event.key.toLowerCase();
  if (event.shiftKey && key !== "arrowleft" && key !== "arrowright" && key !== "?") return null;
  if (key === " " || key === "k") return "toggle";
  if (key === "arrowleft") return event.shiftKey ? "previous-second" : "previous-frame";
  if (key === "arrowright") return event.shiftKey ? "next-second" : "next-frame";
  if (key === "j") return "back-five";
  if (key === "l") return "forward-five";
  if (key === "[") return "slower";
  if (key === "]") return "faster";
  if (key === "1") return "normal-speed";
  if (key === "home") return "first-frame";
  if (key === "end") return "last-frame";
  if (key === "pageup") return "previous-episode";
  if (key === "pagedown") return "next-episode";
  if (key === "f") return "fullscreen";
  if (key === "?") return "help";
  return null;
}
