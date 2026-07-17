import {
  forwardRef,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { api } from "../api";
import { targetMediaTime } from "../playback";
import type { MediaDescriptor, ProxyJob } from "../types";
import { Icon } from "./Icon";

interface CameraTileProps {
  camera: MediaDescriptor;
  datasetId: string;
  episodeId: string;
  frame: number;
  fps: number;
  rate: number;
  pinned: boolean;
  active: boolean;
  onPin: () => void;
  onActivate: () => void;
  registerVideo: (mediaId: string, node: HTMLVideoElement | null) => void;
}

const unsupportedCodec = /^(ffv1|hevc|h265|av1|rawvideo|prores)/i;
const PREVIEW_WIDTH_KEY = "lerobot-viewer.preview-width";
const MIN_PREVIEW_WIDTH = 220;
const MAX_PREVIEW_WIDTH = 640;
const DEFAULT_PREVIEW_WIDTH = 320;

function initialPreviewWidth(): number {
  if (typeof window === "undefined") return DEFAULT_PREVIEW_WIDTH;
  try {
    const raw = window.localStorage.getItem(PREVIEW_WIDTH_KEY);
    if (raw === null) return DEFAULT_PREVIEW_WIDTH;
    const stored = Number(raw);
    return Number.isFinite(stored)
      ? Math.max(MIN_PREVIEW_WIDTH, Math.min(MAX_PREVIEW_WIDTH, stored))
      : DEFAULT_PREVIEW_WIDTH;
  } catch {
    return DEFAULT_PREVIEW_WIDTH;
  }
}

function mimeCodecToken(codec: string): string {
  const normalized = codec.toLocaleLowerCase();
  if (normalized === "h264" || normalized === "avc" || normalized === "avc1")
    return "avc1.42E01E";
  if (normalized === "hevc" || normalized === "h265" || normalized === "h.265") return "hvc1";
  if (normalized === "av1" || normalized === "av01") return "av01.0.08M.08";
  if (normalized === "vp9" || normalized === "vp09") return "vp09.00.10.08";
  return codec;
}

async function directPlaybackSupported(camera: MediaDescriptor): Promise<boolean> {
  if (!camera.url) return false;
  if (camera.kind === "image_sequence") return false;
  const video = document.createElement("video");
  const contentType = camera.codec
    ? `${camera.mimeType}; codecs="${mimeCodecToken(camera.codec)}"`
    : camera.mimeType;
  if (!video.canPlayType(contentType) && camera.codec && unsupportedCodec.test(camera.codec)) return false;

  if (navigator.mediaCapabilities?.decodingInfo && camera.codec) {
    try {
      const info = await navigator.mediaCapabilities.decodingInfo({
        type: "file",
        video: {
          contentType,
          width: camera.width ?? 640,
          height: camera.height ?? 480,
          bitrate: 5_000_000,
          framerate: camera.fps ?? 30,
        },
      });
      return info.supported;
    } catch {
      // canPlayType remains the broadest fallback for incomplete codec metadata.
    }
  }
  return video.canPlayType(contentType) !== "" || !camera.codec;
}

function CameraTile({
  camera,
  datasetId,
  episodeId,
  frame,
  fps,
  rate,
  pinned,
  active,
  onPin,
  onActivate,
  registerVideo,
}: CameraTileProps) {
  const tileRef = useRef<HTMLDivElement>(null);
  const directSource =
    camera.requiresProxy || camera.kind === "image_sequence" || camera.status !== "ready"
      ? null
      : camera.url;
  const [source, setSource] = useState(directSource);
  const [proxy, setProxy] = useState<ProxyJob | null>(null);
  const [error, setError] = useState<string | null>(camera.error ?? null);
  const requestedProxy = useRef(false);
  const mounted = useRef(true);
  const videoNode = useRef<HTMLVideoElement | null>(null);
  const registeredNode = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    mounted.current = true;
    setSource(directSource);
    setProxy(null);
    setError(camera.error ?? null);
    requestedProxy.current = false;
    return () => {
      mounted.current = false;
    };
  }, [camera.error, camera.id, directSource]);

  const requestProxy = useCallback(async () => {
    if (requestedProxy.current || camera.status === "missing") return;
    requestedProxy.current = true;
    setError(null);
    try {
      let job = await api.startProxy(datasetId, episodeId, camera.id);
      if (!mounted.current) return;
      setProxy(job);
      while (job.status === "queued" || job.status === "running") {
        await new Promise((resolve) => window.setTimeout(resolve, 700));
        if (!mounted.current) return;
        job = await api.getProxy(job.id);
        if (!mounted.current) return;
        setProxy(job);
      }
      if (job.status === "ready" && job.url) setSource(job.url);
      else if (job.status === "error") setError(job.error ?? "Transcoding failed");
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : "Unable to create proxy");
    }
  }, [camera.id, camera.status, datasetId, episodeId]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const supported =
        !camera.requiresProxy && camera.status === "ready"
          ? await directPlaybackSupported(camera)
          : false;
      if (!cancelled && !supported && camera.status !== "missing") void requestProxy();
    })();
    return () => {
      cancelled = true;
    };
  }, [camera, requestProxy]);

  const unregisterVideo = useCallback(() => {
    if (!registeredNode.current) return;
    registerVideo(camera.id, null);
    registeredNode.current = null;
  }, [camera.id, registerVideo]);

  const videoRef = useCallback(
    (node: HTMLVideoElement | null) => {
      if (!node) unregisterVideo();
      videoNode.current = node;
    },
    [unregisterVideo],
  );

  const registerPlayableVideo = useCallback(
    (node: HTMLVideoElement) => {
      if (node !== videoNode.current || node.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;
      if (registeredNode.current === node) return;
      unregisterVideo();
      registeredNode.current = node;
      registerVideo(camera.id, node);
    },
    [camera.id, registerVideo, unregisterVideo],
  );

  useEffect(() => unregisterVideo, [unregisterVideo]);

  const proxyBusy = proxy?.status === "queued" || proxy?.status === "running";
  const unavailable = camera.status === "missing" || (!source && !proxyBusy);

  return (
    <div
      ref={tileRef}
      className={`camera-tile ${pinned ? "pinned" : ""} ${active ? "active" : ""}`}
      onClick={onActivate}
    >
      <div className="camera-toolbar">
        <div className="camera-identity">
          <span className={`live-indicator ${unavailable ? "offline" : ""}`} />
          <span>{camera.label}</span>
          {camera.displayOnly && <span className="depth-badge">Display only</span>}
        </div>
        <div className="camera-actions">
          {camera.codec && <span className="codec-badge">{camera.codec.toUpperCase()}</span>}
          <button
            type="button"
            className={`tile-action ${pinned ? "selected" : ""}`}
            onClick={(event) => {
              event.stopPropagation();
              onPin();
            }}
            aria-label={pinned ? "Unpin camera" : "Pin camera"}
            title={pinned ? "Unpin camera" : "Pin camera"}
          >
            <Icon name="pin" />
          </button>
          <button
            type="button"
            className="tile-action"
            onClick={(event) => {
              event.stopPropagation();
              void tileRef.current?.requestFullscreen();
            }}
            aria-label="Fullscreen camera"
            title="Fullscreen camera"
          >
            <Icon name="fullscreen" />
          </button>
        </div>
      </div>
      <div className="camera-viewport">
        {source && camera.status !== "missing" ? (
          <video
            key={source}
            ref={videoRef}
            src={source}
            data-source-offset={source === camera.url ? camera.sourceOffset : 0}
            data-source-end={
              source === camera.url
                ? camera.sourceEnd
                : camera.duration === undefined
                  ? undefined
                  : camera.duration
            }
            muted
            playsInline
            preload="metadata"
            disablePictureInPicture
            onLoadedMetadata={(event) => {
              const video = event.currentTarget;
              video.playbackRate = rate;
              const effectiveOffset = source === camera.url ? camera.sourceOffset : 0;
              const effectiveEnd =
                source === camera.url ? camera.sourceEnd : camera.duration;
              try {
                const target = targetMediaTime(frame, fps, effectiveOffset);
                const lastFrame =
                  effectiveEnd === undefined
                    ? target
                    : Math.max(effectiveOffset, effectiveEnd - 1 / Math.max(fps, 0.001));
                video.currentTime = Math.min(target, lastFrame);
              } catch {
                // The controller retries once media becomes seekable.
              }
            }}
            onLoadedData={(event) => registerPlayableVideo(event.currentTarget)}
            onCanPlay={(event) => registerPlayableVideo(event.currentTarget)}
            onError={() => {
              unregisterVideo();
              if (source === camera.url) void requestProxy();
              else setError("The browser could not decode this proxy");
            }}
          />
        ) : (
          <div className="camera-placeholder">
            <span className="camera-placeholder-icon"><Icon name="camera" /></span>
            <strong>{camera.status === "missing" ? "Camera unavailable" : "Preparing stream"}</strong>
            <span>{camera.status === "missing" ? camera.error ?? "Media file not found" : "Waiting for a playable source"}</span>
          </div>
        )}
        {proxyBusy && (
          <div className="transcode-overlay">
            <span className="loader" />
            <div>
              <strong>{proxy.status === "queued" ? "Queued for transcoding" : "Creating H.264 proxy"}</strong>
              <span>{Math.round(proxy.progress * 100)}%{proxy.encoder ? ` · ${proxy.encoder}` : ""}</span>
            </div>
            <div className="transcode-progress"><span style={{ width: `${proxy.progress * 100}%` }} /></div>
          </div>
        )}
        {error && camera.status !== "missing" && !proxyBusy && (
          <div className="camera-error"><Icon name="warning" /><span>{error}</span></div>
        )}
      </div>
      <div className="camera-footer">
        <span>{camera.width && camera.height ? `${camera.width} × ${camera.height}` : "Resolution unknown"}</span>
        <span>{(camera.fps ?? fps).toFixed(2)} fps</span>
      </div>
    </div>
  );
}

export const CameraGrid = forwardRef<
  HTMLDivElement,
  {
    cameras: MediaDescriptor[];
    datasetId: string;
    episodeId: string;
    frame: number;
    fps: number;
    rate: number;
    registerVideo: (mediaId: string, node: HTMLVideoElement | null) => void;
  }
>(function CameraGrid(
  { cameras, datasetId, episodeId, frame, fps, rate, registerVideo },
  ref,
) {
  const [pinned, setPinned] = useState<string | null>(null);
  const [active, setActive] = useState<string | null>(cameras[0]?.id ?? null);
  const [previewWidth, setPreviewWidth] = useState(initialPreviewWidth);

  useEffect(() => {
    setPinned(null);
    setActive(cameras[0]?.id ?? null);
  }, [datasetId, episodeId, cameras]);

  useEffect(() => {
    try {
      window.localStorage.setItem(PREVIEW_WIDTH_KEY, String(previewWidth));
    } catch {
      // Preview sizing remains functional when persistent storage is disabled.
    }
  }, [previewWidth]);

  const ordered = useMemo(() => {
    if (!pinned) return cameras.slice(0, 8);
    return [...cameras].slice(0, 8).sort((camera) => (camera.id === pinned ? -1 : 0));
  }, [cameras, pinned]);

  const gridStyle = {
    "--camera-preview-width": `${previewWidth}px`,
  } as CSSProperties;

  return (
    <section className="camera-grid-section">
      <div className="preview-size-control">
        <div className="preview-size-label">
          <Icon name="camera" />
          <span>Image preview width</span>
        </div>
        <span className="preview-size-bound">Compact</span>
        <input
          type="range"
          min={MIN_PREVIEW_WIDTH}
          max={MAX_PREVIEW_WIDTH}
          step={20}
          value={previewWidth}
          onChange={(event) => setPreviewWidth(Number(event.target.value))}
          aria-label="Image preview width"
          aria-valuetext={`${previewWidth} pixels wide`}
        />
        <span className="preview-size-bound">Large</span>
        <output>{previewWidth}px</output>
      </div>
      <div
        className={`camera-grid camera-count-${Math.min(8, ordered.length)} ${pinned ? "has-pinned" : ""}`}
        ref={ref}
        style={gridStyle}
      >
        {ordered.map((camera) => (
          <CameraTile
            key={camera.id}
            camera={camera}
            datasetId={datasetId}
            episodeId={episodeId}
            frame={frame}
            fps={fps}
            rate={rate}
            registerVideo={registerVideo}
            pinned={pinned === camera.id}
            active={active === camera.id}
            onPin={() => setPinned((current) => (current === camera.id ? null : camera.id))}
            onActivate={() => setActive(camera.id)}
          />
        ))}
        {ordered.length === 0 && (
          <div className="no-cameras">
            <span className="empty-icon"><Icon name="camera" /></span>
            <strong>No image observations</strong>
            <span>This episode can still be explored through its state plots.</span>
          </div>
        )}
      </div>
    </section>
  );
});
