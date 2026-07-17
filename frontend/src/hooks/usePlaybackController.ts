import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  PLAYBACK_RATES,
  boundedTargetMediaTime,
  clampFrame,
  driftCorrection,
  frameToTime,
  initialPlaybackState,
  playbackReducer,
  timeToFrame,
} from "../playback";
import type { EpisodeManifest, MediaDescriptor } from "../types";

export interface PlaybackController {
  frame: number;
  frameCount: number;
  fps: number;
  rate: number;
  playing: boolean;
  seeking: boolean;
  currentTime: number;
  duration: number;
  registerVideo: (mediaId: string, node: HTMLVideoElement | null) => void;
  play: () => Promise<void>;
  pause: () => void;
  toggle: () => void;
  seekFrame: (frame: number) => Promise<void>;
  step: (frames: number) => Promise<void>;
  seekSeconds: (seconds: number) => Promise<void>;
  previewFrame: (frame: number) => void;
  beginScrub: () => void;
  endScrub: (frame: number) => Promise<void>;
  setRate: (rate: number) => void;
  changeRate: (direction: -1 | 1) => void;
}

const waitForSeek = (video: HTMLVideoElement, target: number): Promise<void> =>
  new Promise((resolve) => {
    let settled = false;
    let frameHandle: number | null = null;
    const frameVideo = video;
    const finish = () => {
      if (settled) return;
      settled = true;
      video.removeEventListener("seeked", afterSeek);
      if (frameHandle !== null && typeof frameVideo.cancelVideoFrameCallback === "function")
        frameVideo.cancelVideoFrameCallback(frameHandle);
      resolve();
    };
    const afterSeek = () => {
      if (typeof frameVideo.requestVideoFrameCallback === "function") {
        frameHandle = frameVideo.requestVideoFrameCallback(() => finish());
      } else {
        requestAnimationFrame(() => finish());
      }
    };
    const upper = Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.0001) : target;
    const boundedTarget = Math.max(0, Math.min(target, upper));
    if (!video.seeking && Math.abs(video.currentTime - boundedTarget) <= 0.0005) {
      finish();
      return;
    }
    video.addEventListener("seeked", afterSeek, { once: true });
    window.setTimeout(finish, 1_000);
    try {
      video.currentTime = boundedTarget;
    } catch {
      finish();
    }
  });

function effectiveOffset(video: HTMLVideoElement, camera: MediaDescriptor): number {
  const value = Number(video.dataset.sourceOffset);
  return Number.isFinite(value) ? value : camera.sourceOffset;
}

function effectiveEnd(video: HTMLVideoElement): number | undefined {
  const value = Number(video.dataset.sourceEnd);
  return Number.isFinite(value) ? value : undefined;
}

export function usePlaybackController(manifest: EpisodeManifest | null): PlaybackController {
  const [state, dispatch] = useReducer(playbackReducer, initialPlaybackState);
  const [videoEpoch, setVideoEpoch] = useState(0);
  const videos = useRef(new Map<string, HTMLVideoElement>());
  const playingRef = useRef(false);
  const frameRef = useRef(0);
  const rateRef = useRef(1);
  const scrubResume = useRef(false);
  const scrubbingRef = useRef(false);
  const previewRaf = useRef<number | null>(null);
  const exhaustedVideos = useRef(new Set<string>());
  const endedHandlers = useRef(new Map<HTMLVideoElement, EventListener>());

  const cameras = manifest?.cameras ?? [];
  const cameraMap = useMemo(
    () => new Map(cameras.map((camera) => [camera.id, camera])),
    [cameras],
  );
  const fps = manifest?.fps ?? 30;
  const frameCount = manifest?.frameCount ?? 0;

  useEffect(() => {
    playingRef.current = state.playing;
    frameRef.current = state.frame;
    rateRef.current = state.rate;
  }, [state.frame, state.playing, state.rate]);

  useEffect(() => {
    for (const video of videos.current.values()) video.pause();
    dispatch({ type: "reset", frameCount, fps });
    playingRef.current = false;
    frameRef.current = 0;
    rateRef.current = 1;
    scrubbingRef.current = false;
    exhaustedVideos.current.clear();
    setVideoEpoch((value) => value + 1);
  }, [manifest?.datasetId, manifest?.episodeId, frameCount, fps]);

  const registerVideo = useCallback((mediaId: string, node: HTMLVideoElement | null) => {
    const current = videos.current.get(mediaId);
    const detachEnded = (video: HTMLVideoElement) => {
      const handler = endedHandlers.current.get(video);
      if (handler) video.removeEventListener("ended", handler);
      endedHandlers.current.delete(video);
    };
    if (node) {
      if (current === node) return;
      if (current) detachEnded(current);
      videos.current.set(mediaId, node);
      exhaustedVideos.current.delete(mediaId);
      const onEnded = () => {
        exhaustedVideos.current.add(mediaId);
        setVideoEpoch((value) => value + 1);
      };
      endedHandlers.current.set(node, onEnded);
      node.addEventListener("ended", onEnded);
      node.playbackRate = rateRef.current;
      if (playingRef.current) void node.play().catch(() => undefined);
    } else if (current) {
      current.pause();
      detachEnded(current);
      videos.current.delete(mediaId);
      exhaustedVideos.current.delete(mediaId);
    } else {
      return;
    }
    setVideoEpoch((value) => value + 1);
  }, []);

  const pause = useCallback(() => {
    for (const video of videos.current.values()) video.pause();
    playingRef.current = false;
    dispatch({ type: "playing", playing: false });
  }, []);

  const applyFrame = useCallback(
    async (requestedFrame: number, wait: boolean) => {
      const nextFrame = clampFrame(requestedFrame, frameCount);
      frameRef.current = nextFrame;
      dispatch({ type: "frame", frame: nextFrame });

      const operations: Promise<void>[] = [];
      const episodeTime = frameToTime(nextFrame, fps);
      for (const [mediaId, video] of videos.current.entries()) {
        const camera = cameraMap.get(mediaId);
        if (!camera) continue;
        const offset = effectiveOffset(video, camera);
        const end = effectiveEnd(video);
        const target = boundedTargetMediaTime(nextFrame, fps, offset, end);
        const lastEpisodeFrame =
          end === undefined ? Number.POSITIVE_INFINITY : Math.max(0, end - offset - 1 / fps);
        if (episodeTime <= lastEpisodeFrame + 0.0005) exhaustedVideos.current.delete(mediaId);
        else exhaustedVideos.current.add(mediaId);
        if (wait) operations.push(waitForSeek(video, target));
        else {
          try {
            if (Math.abs(video.currentTime - target) > 0.0005) video.currentTime = target;
          } catch {
            // A video may not have loaded metadata during a scrub preview yet.
          }
        }
      }
      if (wait) await Promise.all(operations);
    },
    [cameraMap, fps, frameCount],
  );

  const play = useCallback(async () => {
    if (!manifest || frameCount <= 0) return;
    if (frameRef.current >= frameCount - 1) await applyFrame(0, true);

    const starts: Promise<unknown>[] = [];
    for (const [mediaId, video] of videos.current.entries()) {
      const camera = cameraMap.get(mediaId);
      if (!camera) continue;
      const offset = effectiveOffset(video, camera);
      const end = effectiveEnd(video);
      const episodeTime = frameToTime(frameRef.current, fps);
      const target = boundedTargetMediaTime(frameRef.current, fps, offset, end);
      if (Math.abs(video.currentTime - target) > 2 / fps) {
        try {
          video.currentTime = target;
        } catch {
          // The clock fallback below still drives state-only or not-yet-loaded views.
        }
      }
      video.playbackRate = rateRef.current;
      if (end !== undefined && episodeTime > Math.max(0, end - offset - 1 / fps) + 0.0005) {
        video.pause();
        exhaustedVideos.current.add(mediaId);
        continue;
      }
      exhaustedVideos.current.delete(mediaId);
      starts.push(video.play().catch(() => undefined));
    }
    await Promise.all(starts);
    playingRef.current = true;
    dispatch({ type: "playing", playing: true });
  }, [applyFrame, cameraMap, fps, frameCount, manifest]);

  const toggle = useCallback(() => {
    if (playingRef.current) pause();
    else void play();
  }, [pause, play]);

  const seekFrame = useCallback(
    async (requestedFrame: number) => {
      const resume = playingRef.current;
      pause();
      dispatch({ type: "seeking", seeking: true });
      try {
        await applyFrame(requestedFrame, true);
        if (resume) await play();
      } finally {
        dispatch({ type: "seeking", seeking: false });
      }
    },
    [applyFrame, pause, play],
  );

  const step = useCallback(
    async (frames: number) => {
      pause();
      dispatch({ type: "seeking", seeking: true });
      try {
        await applyFrame(frameRef.current + frames, true);
      } finally {
        dispatch({ type: "seeking", seeking: false });
      }
    },
    [applyFrame, pause],
  );

  const seekSeconds = useCallback(
    (seconds: number) => seekFrame(frameRef.current + Math.round(seconds * fps)),
    [fps, seekFrame],
  );

  const previewFrame = useCallback(
    (requestedFrame: number) => {
      const nextFrame = clampFrame(requestedFrame, frameCount);
      frameRef.current = nextFrame;
      dispatch({ type: "frame", frame: nextFrame });
      if (previewRaf.current !== null) return;
      previewRaf.current = requestAnimationFrame(() => {
        previewRaf.current = null;
        void applyFrame(frameRef.current, false);
      });
    },
    [applyFrame, frameCount],
  );

  const beginScrub = useCallback(() => {
    if (scrubbingRef.current) return;
    scrubbingRef.current = true;
    scrubResume.current = playingRef.current;
    pause();
    dispatch({ type: "seeking", seeking: true });
  }, [pause]);

  const endScrub = useCallback(
    async (requestedFrame: number) => {
      const shouldResume = scrubResume.current;
      scrubbingRef.current = false;
      scrubResume.current = false;
      try {
        await applyFrame(requestedFrame, true);
        if (shouldResume) await play();
      } finally {
        dispatch({ type: "seeking", seeking: false });
      }
    },
    [applyFrame, play],
  );

  const setRate = useCallback((rate: number) => {
    const next = PLAYBACK_RATES.includes(rate as (typeof PLAYBACK_RATES)[number]) ? rate : 1;
    rateRef.current = next;
    for (const video of videos.current.values()) video.playbackRate = next;
    dispatch({ type: "rate", rate: next });
  }, []);

  const changeRate = useCallback(
    (direction: -1 | 1) => {
      const index = PLAYBACK_RATES.findIndex((rate) => rate === rateRef.current);
      const nextIndex = Math.max(0, Math.min(PLAYBACK_RATES.length - 1, index + direction));
      setRate(PLAYBACK_RATES[nextIndex]);
    },
    [setRate],
  );

  useEffect(() => {
    if (!state.playing || !manifest) return undefined;
    const episodeClock = frameToTime(frameRef.current, fps);
    const masterCamera = cameras.find((camera) => {
      const video = videos.current.get(camera.id);
      if (!video || exhaustedVideos.current.has(camera.id)) return false;
      const end = effectiveEnd(video);
      if (end === undefined) return true;
      return episodeClock <= Math.max(0, end - effectiveOffset(video, camera) - 1 / fps) + 0.0005;
    });
    const master = masterCamera
      ? videos.current.get(masterCamera.id)
      : undefined;
    let frameCallback: number | null = null;
    let animationFrame: number | null = null;
    let cancelled = false;
    const startedAt = performance.now();
    const startedFrame = frameRef.current;

    const commitTime = (episodeTime: number) => {
      if (cancelled) return;
      const bounded = Math.max(0, episodeTime);
      if (bounded >= manifest.duration || timeToFrame(bounded, fps, frameCount) >= frameCount - 1) {
        frameRef.current = Math.max(0, frameCount - 1);
        dispatch({ type: "frame", frame: frameRef.current });
        for (const video of videos.current.values()) video.pause();
        playingRef.current = false;
        dispatch({ type: "playing", playing: false });
        return;
      }
      const nextFrame = timeToFrame(bounded, fps, frameCount);
      frameRef.current = nextFrame;
      dispatch({ type: "frame", frame: nextFrame });

      for (const [mediaId, slave] of videos.current.entries()) {
        if (slave === master) continue;
        const camera = cameraMap.get(mediaId);
        if (!camera) continue;
        const offset = effectiveOffset(slave, camera);
        const end = effectiveEnd(slave);
        const target = boundedTargetMediaTime(
          timeToFrame(bounded, fps, frameCount),
          fps,
          offset,
          end,
        );
        if (end !== undefined && bounded > Math.max(0, end - offset - 1 / fps) + 0.0005) {
          if (Math.abs(slave.currentTime - target) > 0.0005) {
            try {
              slave.currentTime = target;
            } catch {
              // The final available frame is best-effort for a degraded camera.
            }
          }
          slave.pause();
          continue;
        }
        const drift = slave.currentTime - target;
        const correction = driftCorrection(drift, fps);
        if (correction.kind === "seek") {
          try {
            slave.currentTime = target;
          } catch {
            // Missing or corrupt slave media is isolated to its tile.
          }
        }
        slave.playbackRate = rateRef.current * correction.rateScale;
        if (slave.paused && playingRef.current) void slave.play().catch(() => undefined);
      }
    };

    if (master && masterCamera && typeof master.requestVideoFrameCallback === "function") {
      const onFrame = (_now: DOMHighResTimeStamp, metadata: VideoFrameCallbackMetadata) => {
        const offset = effectiveOffset(master, masterCamera);
        const end = effectiveEnd(master);
        const episodeTime = metadata.mediaTime - offset;
        commitTime(episodeTime);
        if (end !== undefined && metadata.mediaTime >= end - 1 / fps - 0.0005) {
          master.pause();
          exhaustedVideos.current.add(masterCamera.id);
          setVideoEpoch((value) => value + 1);
          return;
        }
        if (!cancelled && playingRef.current)
          frameCallback = master.requestVideoFrameCallback(onFrame);
      };
      frameCallback = master.requestVideoFrameCallback(onFrame);
    } else {
      const tick = (now: number) => {
        const episodeTime = master && masterCamera
          ? master.currentTime - effectiveOffset(master, masterCamera)
          : frameToTime(startedFrame, fps) +
            ((now - startedAt) / 1000) * rateRef.current;
        commitTime(episodeTime);
        if (!cancelled && playingRef.current) animationFrame = requestAnimationFrame(tick);
      };
      animationFrame = requestAnimationFrame(tick);
    }

    return () => {
      cancelled = true;
      if (
        frameCallback !== null &&
        master &&
        typeof master.cancelVideoFrameCallback === "function"
      )
        master.cancelVideoFrameCallback(frameCallback);
      if (animationFrame !== null) cancelAnimationFrame(animationFrame);
    };
  }, [cameraMap, cameras, fps, frameCount, manifest, state.playing, videoEpoch]);

  useEffect(
    () => () => {
      if (previewRaf.current !== null) cancelAnimationFrame(previewRaf.current);
      for (const video of videos.current.values()) {
        video.pause();
        const handler = endedHandlers.current.get(video);
        if (handler) video.removeEventListener("ended", handler);
      }
      endedHandlers.current.clear();
    },
    [],
  );

  return {
    ...state,
    currentTime: frameToTime(state.frame, state.fps),
    duration: manifest?.duration ?? frameToTime(state.frameCount, state.fps),
    registerVideo,
    play,
    pause,
    toggle,
    seekFrame,
    step,
    seekSeconds,
    previewFrame,
    beginScrub,
    endScrub,
    setRate,
    changeRate,
  };
}
