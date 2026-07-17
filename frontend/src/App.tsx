import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { CameraGrid } from "./components/CameraGrid";
import { DatasetBrowser } from "./components/DatasetBrowser";
import { DebugEvents } from "./components/DebugEvents";
import { EpisodeSidebar } from "./components/EpisodeSidebar";
import { HelpDialog } from "./components/HelpDialog";
import { Icon } from "./components/Icon";
import { StateCharts } from "./components/StateCharts";
import { TransportControls } from "./components/TransportControls";
import { useDebouncedValue } from "./hooks/useDebouncedValue";
import { usePlaybackController } from "./hooks/usePlaybackController";
import { useTheme } from "./hooks/useTheme";
import { isTypingTarget, resolveShortcut } from "./playback";
import type {
  AppConfig,
  DatasetSummary,
  DebugEventTimeline,
  EpisodeManifest,
  EpisodeSummary,
  StateTimeline,
} from "./types";

const PAGE_SIZE = 200;
const SIDEBARS_HIDDEN_KEY = "lerobot-viewer.sidebars-hidden";

function initialSidebarsHidden(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(SIDEBARS_HIDDEN_KEY) === "true";
  } catch {
    return false;
  }
}

function errorMessage(reason: unknown): string {
  return reason instanceof Error ? reason.message : "An unexpected error occurred";
}

function ViewerWelcome() {
  return (
    <div className="viewer-welcome">
      <div className="welcome-mark">
        <span /><span /><span />
        <Icon name="activity" />
      </div>
      <p className="eyebrow">LeRobot Dataset Viewer</p>
      <h1>Inspect every episode,<br />frame by frame.</h1>
      <p>
        Choose a dataset and episode to stream synchronized cameras and explore
        state observations without changing source data.
      </p>
      <div className="welcome-cards">
        <span><kbd>Space</kbd> Play</span>
        <span><kbd>←</kbd><kbd>→</kbd> Step</span>
        <span><kbd>?</kbd> Shortcuts</span>
      </div>
    </div>
  );
}

function ManifestSkeleton() {
  return (
    <div className="manifest-skeleton">
      <div className="skeleton-line wide shimmer" />
      <div className="skeleton-line shimmer" />
      <div className="skeleton-camera shimmer" />
      <div className="skeleton-camera shimmer" />
    </div>
  );
}

function AppHeader({
  config,
  theme,
  sidebarsHidden,
  onToggleSidebars,
  onCycleTheme,
  onHelp,
}: {
  config: AppConfig | null;
  theme: "system" | "dark" | "light";
  sidebarsHidden: boolean;
  onToggleSidebars: () => void;
  onCycleTheme: () => void;
  onHelp: () => void;
}) {
  return (
    <header className="app-header">
      <div className="brand">
        <span className="brand-mark"><Icon name="activity" /></span>
        <span className="brand-copy"><strong>LeRobot</strong><span>VIEWER</span></span>
      </div>
      <div className="header-center">
        <span className="connection-status"><i /> Local session</span>
        <span className="header-divider" />
        <span className="header-root" title={config?.rootName}>{config?.rootName ?? "Connecting…"}</span>
      </div>
      <div className="header-actions">
        <span className="readonly-header">READ ONLY</span>
        <button
          type="button"
          className={`header-button ${sidebarsHidden ? "selected" : ""}`}
          onClick={onToggleSidebars}
          aria-label={sidebarsHidden ? "Show sidebars" : "Hide sidebars"}
          aria-pressed={sidebarsHidden}
          title={sidebarsHidden ? "Show dataset and episode sidebars" : "Hide dataset and episode sidebars"}
        >
          <Icon name="sidebar" />
          <span>{sidebarsHidden ? "Show sidebars" : "Hide sidebars"}</span>
        </button>
        <button
          type="button"
          className="header-button"
          onClick={onCycleTheme}
          title={`Theme: ${theme}. Click to change.`}
          aria-label={`Theme: ${theme}. Click to change.`}
        >
          <Icon name={theme === "light" ? "sun" : "moon"} />
          <span>{theme}</span>
        </button>
        <button type="button" className="header-button compact" onClick={onHelp} aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)">
          <Icon name="help" />
        </button>
      </div>
    </header>
  );
}

export default function App() {
  const { theme, cycleTheme } = useTheme();
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [datasetLoading, setDatasetLoading] = useState(true);
  const [rescanning, setRescanning] = useState(false);
  const [datasetError, setDatasetError] = useState<string>();
  const [selectedDataset, setSelectedDataset] = useState<DatasetSummary | null>(null);

  const [episodeQuery, setEpisodeQuery] = useState("");
  const debouncedEpisodeQuery = useDebouncedValue(episodeQuery, 250);
  const [episodes, setEpisodes] = useState<EpisodeSummary[]>([]);
  const [episodeTotal, setEpisodeTotal] = useState(0);
  const [episodesLoading, setEpisodesLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [episodeError, setEpisodeError] = useState<string>();
  const [selectedEpisode, setSelectedEpisode] = useState<EpisodeSummary | null>(null);

  const [manifest, setManifest] = useState<EpisodeManifest | null>(null);
  const [timeline, setTimeline] = useState<StateTimeline | null>(null);
  const [actionTimeline, setActionTimeline] = useState<StateTimeline | null>(null);
  const [teleoperationTimeline, setTeleoperationTimeline] = useState<StateTimeline | null>(null);
  const [debugEvents, setDebugEvents] = useState<DebugEventTimeline | null>(null);
  const [manifestLoading, setManifestLoading] = useState(false);
  const [stateLoading, setStateLoading] = useState(false);
  const [actionsLoading, setActionsLoading] = useState(false);
  const [teleoperationLoading, setTeleoperationLoading] = useState(false);
  const [debugEventsLoading, setDebugEventsLoading] = useState(false);
  const [manifestError, setManifestError] = useState<string>();
  const [stateError, setStateError] = useState<string>();
  const [actionsError, setActionsError] = useState<string>();
  const [teleoperationError, setTeleoperationError] = useState<string>();
  const [debugEventsError, setDebugEventsError] = useState<string>();
  const [helpOpen, setHelpOpen] = useState(false);
  const [sidebarsHidden, setSidebarsHidden] = useState(initialSidebarsHidden);
  const cameraGridRef = useRef<HTMLDivElement>(null);
  const episodeRequest = useRef(0);

  const controller = usePlaybackController(manifest);
  const controllerRef = useRef(controller);
  controllerRef.current = controller;

  useEffect(() => {
    try {
      window.localStorage.setItem(SIDEBARS_HIDDEN_KEY, String(sidebarsHidden));
    } catch {
      // Sidebar visibility remains functional when persistent storage is disabled.
    }
  }, [sidebarsHidden]);

  useEffect(() => {
    const abort = new AbortController();
    setDatasetLoading(true);
    void Promise.allSettled([api.getConfig(abort.signal), api.listDatasets(abort.signal)]).then(
      ([configResult, datasetResult]) => {
        if (abort.signal.aborted) return;
        if (configResult.status === "fulfilled") setConfig(configResult.value);
        if (datasetResult.status === "fulfilled") {
          setDatasets(datasetResult.value);
          setDatasetError(undefined);
        } else {
          setDatasetError(errorMessage(datasetResult.reason));
        }
        setDatasetLoading(false);
      },
    );
    return () => abort.abort();
  }, []);

  useEffect(() => {
    if (!selectedDataset && datasets.length > 0) {
      setSelectedDataset(datasets.find((dataset) => dataset.status !== "error") ?? datasets[0]);
    } else if (selectedDataset && !datasets.some((dataset) => dataset.id === selectedDataset.id)) {
      setSelectedDataset(null);
    }
  }, [datasets, selectedDataset]);

  const rescan = useCallback(async () => {
    setRescanning(true);
    setDatasetError(undefined);
    try {
      setDatasets(await api.rescanDatasets());
    } catch (reason) {
      setDatasetError(errorMessage(reason));
    } finally {
      setRescanning(false);
    }
  }, []);

  useEffect(() => {
    const requestId = ++episodeRequest.current;
    const abort = new AbortController();
    setSelectedEpisode(null);
    setManifest(null);
    setTimeline(null);
    setActionTimeline(null);
    setTeleoperationTimeline(null);
    setDebugEvents(null);
    setEpisodes([]);
    setEpisodeTotal(0);
    setEpisodeError(undefined);
    if (!selectedDataset) return () => abort.abort();
    setEpisodesLoading(true);
    void api
      .listEpisodes(selectedDataset.id, {
        offset: 0,
        limit: PAGE_SIZE,
        search: debouncedEpisodeQuery,
        signal: abort.signal,
      })
      .then((page) => {
        if (requestId !== episodeRequest.current) return;
        setEpisodes(page.items);
        setEpisodeTotal(page.total);
        setEpisodesLoading(false);
        if (page.items.length > 0) setSelectedEpisode(page.items[0]);
      })
      .catch((reason) => {
        if (abort.signal.aborted || requestId !== episodeRequest.current) return;
        setEpisodeError(errorMessage(reason));
        setEpisodesLoading(false);
      });
    return () => abort.abort();
  }, [debouncedEpisodeQuery, selectedDataset]);

  const loadMoreEpisodes = useCallback(async (): Promise<EpisodeSummary[]> => {
    if (!selectedDataset || loadingMore || episodes.length >= episodeTotal) return [];
    setLoadingMore(true);
    try {
      const page = await api.listEpisodes(selectedDataset.id, {
        offset: episodes.length,
        limit: PAGE_SIZE,
        search: debouncedEpisodeQuery,
      });
      setEpisodes((current) => {
        const ids = new Set(current.map((episode) => episode.id));
        return [...current, ...page.items.filter((episode) => !ids.has(episode.id))];
      });
      setEpisodeTotal(page.total);
      return page.items;
    } catch (reason) {
      setEpisodeError(errorMessage(reason));
      return [];
    } finally {
      setLoadingMore(false);
    }
  }, [debouncedEpisodeQuery, episodeTotal, episodes.length, loadingMore, selectedDataset]);

  useEffect(() => {
    const abort = new AbortController();
    setManifest(null);
    setTimeline(null);
    setActionTimeline(null);
    setTeleoperationTimeline(null);
    setDebugEvents(null);
    setManifestError(undefined);
    setStateError(undefined);
    setActionsError(undefined);
    setTeleoperationError(undefined);
    setDebugEventsError(undefined);
    if (!selectedDataset || !selectedEpisode) return () => abort.abort();
    setManifestLoading(true);
    setStateLoading(true);
    setActionsLoading(true);
    setTeleoperationLoading(true);
    setDebugEventsLoading(true);
    void api
      .getManifest(selectedDataset.id, selectedEpisode.index, abort.signal)
      .then((value) => {
        setManifest(value);
        setManifestLoading(false);
      })
      .catch((reason) => {
        if (abort.signal.aborted) return;
        setManifestError(errorMessage(reason));
        setManifestLoading(false);
      });
    void api
      .getState(selectedDataset.id, selectedEpisode.index, abort.signal)
      .then((value) => {
        setTimeline(value);
        setStateLoading(false);
      })
      .catch((reason) => {
        if (abort.signal.aborted) return;
        setStateError(errorMessage(reason));
        setStateLoading(false);
      });
    void api
      .getEvents(selectedDataset.id, selectedEpisode.index, abort.signal)
      .then((value) => {
        setDebugEvents(value);
        setDebugEventsLoading(false);
      })
      .catch((reason) => {
        if (abort.signal.aborted) return;
        setDebugEventsError(errorMessage(reason));
        setDebugEventsLoading(false);
      });
    void api
      .getActions(selectedDataset.id, selectedEpisode.index, abort.signal)
      .then((value) => {
        setActionTimeline(value);
        setActionsLoading(false);
      })
      .catch((reason) => {
        if (abort.signal.aborted) return;
        setActionsError(errorMessage(reason));
        setActionsLoading(false);
      });
    void api
      .getTeleoperation(selectedDataset.id, selectedEpisode.index, abort.signal)
      .then((value) => {
        setTeleoperationTimeline(value);
        setTeleoperationLoading(false);
      })
      .catch((reason) => {
        if (abort.signal.aborted) return;
        setTeleoperationError(errorMessage(reason));
        setTeleoperationLoading(false);
      });
    return () => abort.abort();
  }, [selectedDataset, selectedEpisode]);

  const selectAdjacentEpisode = useCallback(
    async (direction: -1 | 1) => {
      if (!selectedEpisode) return;
      const current = episodes.findIndex((episode) => episode.id === selectedEpisode.id);
      if (current < 0) return;
      const target = episodes[current + direction];
      if (target) {
        setSelectedEpisode(target);
        return;
      }
      if (direction === 1 && episodes.length < episodeTotal) {
        const added = await loadMoreEpisodes();
        if (added[0]) setSelectedEpisode(added[0]);
      }
    },
    [episodeTotal, episodes, loadMoreEpisodes, selectedEpisode],
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isTypingTarget(event.target)) return;
      const action = resolveShortcut(event);
      if (!action) return;
      event.preventDefault();
      if (helpOpen) {
        if (action === "help") setHelpOpen(false);
        return;
      }
      const playback = controllerRef.current;
      switch (action) {
        case "toggle": playback.toggle(); break;
        case "previous-frame": void playback.step(-1); break;
        case "next-frame": void playback.step(1); break;
        case "previous-second": void playback.seekSeconds(-1); break;
        case "next-second": void playback.seekSeconds(1); break;
        case "back-five": void playback.seekSeconds(-5); break;
        case "forward-five": void playback.seekSeconds(5); break;
        case "slower": playback.changeRate(-1); break;
        case "faster": playback.changeRate(1); break;
        case "normal-speed": playback.setRate(1); break;
        case "first-frame": void playback.seekFrame(0); break;
        case "last-frame": void playback.seekFrame(playback.frameCount - 1); break;
        case "previous-episode": void selectAdjacentEpisode(-1); break;
        case "next-episode": void selectAdjacentEpisode(1); break;
        case "fullscreen": {
          const grid = cameraGridRef.current;
          const target = grid?.querySelector<HTMLElement>(".camera-tile.active") ?? grid;
          void target?.requestFullscreen();
          break;
        }
        case "help": setHelpOpen((value) => !value); break;
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [helpOpen, selectAdjacentEpisode]);

  const episodeTitle = selectedEpisode?.label ?? "Episode";
  const currentCameraCount = manifest?.cameras.filter((camera) => camera.status !== "missing").length ?? 0;
  const taskLabel = manifest?.tasks[0] ?? selectedEpisode?.tasks[0];
  const warnings = useMemo(
    () => [
      ...(manifest?.warnings ?? []),
      ...(manifest?.cameras
        .filter((camera) => camera.status === "missing")
        .map((camera) => `${camera.label}: ${camera.error ?? "media missing"}`) ?? []),
    ],
    [manifest],
  );

  return (
    <div className="app-shell">
      <AppHeader
        config={config}
        theme={theme}
        sidebarsHidden={sidebarsHidden}
        onToggleSidebars={() => setSidebarsHidden((hidden) => !hidden)}
        onCycleTheme={cycleTheme}
        onHelp={() => setHelpOpen(true)}
      />
      <div className={`workspace ${sidebarsHidden ? "sidebars-hidden" : ""}`}>
        <DatasetBrowser
          rootName={config?.rootName ?? "Dataset root"}
          datasets={datasets}
          selectedId={selectedDataset?.id ?? null}
          loading={datasetLoading}
          rescanning={rescanning}
          error={datasetError}
          onSelect={(dataset) => {
            setSelectedDataset(dataset);
            setEpisodeQuery("");
          }}
          onRescan={() => void rescan()}
        />
        <EpisodeSidebar
          dataset={selectedDataset}
          episodes={episodes}
          total={episodeTotal}
          selectedId={selectedEpisode?.id ?? null}
          query={episodeQuery}
          loading={episodesLoading}
          loadingMore={loadingMore}
          error={episodeError}
          onQueryChange={setEpisodeQuery}
          onSelect={setSelectedEpisode}
          onLoadMore={() => void loadMoreEpisodes()}
        />
        <main className="viewer-pane">
          {!selectedEpisode ? (
            <ViewerWelcome />
          ) : manifestLoading ? (
            <ManifestSkeleton />
          ) : manifestError ? (
            <div className="viewer-failure">
              <span className="empty-icon"><Icon name="warning" /></span>
              <h2>Episode could not be opened</h2>
              <p>{manifestError}</p>
            </div>
          ) : manifest ? (
            <>
              <div className="viewer-scroll">
                <div className="episode-main-header">
                  <div>
                    <p className="episode-index-label">EPISODE {String(selectedEpisode.index).padStart(3, "0")}</p>
                    <h1>{episodeTitle}</h1>
                    {taskLabel && <p className="task-label">{taskLabel}</p>}
                  </div>
                  <div className="manifest-stats">
                    <span><strong>{manifest.frameCount.toLocaleString()}</strong>frames</span>
                    <i />
                    <span><strong>{manifest.fps.toFixed(2)}</strong>fps</span>
                    <i />
                    <span><strong>{currentCameraCount}</strong>cameras</span>
                  </div>
                </div>
                {warnings.length > 0 && (
                  <div className="warning-banner" title={warnings.join("\n")}>
                    <Icon name="warning" />
                    <span>{warnings[0]}</span>
                    {warnings.length > 1 && <strong>+{warnings.length - 1} more</strong>}
                  </div>
                )}
                <CameraGrid
                  ref={cameraGridRef}
                  cameras={manifest.cameras}
                  datasetId={selectedDataset?.id ?? manifest.datasetId}
                  episodeId={String(manifest.episodeIndex)}
                  frame={controller.frame}
                  fps={controller.fps}
                  rate={controller.rate}
                  registerVideo={controller.registerVideo}
                />
                <DebugEvents
                  timeline={debugEvents}
                  loading={debugEventsLoading}
                  error={debugEventsError}
                  currentFrame={controller.frame}
                  frameCount={controller.frameCount}
                  onSeek={(frameIndex) => void controller.seekFrame(frameIndex)}
                />
                <StateCharts
                  timeline={timeline}
                  actionTimeline={actionTimeline}
                  teleoperationTimeline={teleoperationTimeline}
                  loading={stateLoading}
                  actionsLoading={actionsLoading}
                  teleoperationLoading={teleoperationLoading}
                  error={stateError}
                  actionsError={actionsError}
                  teleoperationError={teleoperationError}
                  currentTime={controller.currentTime}
                  currentFrame={controller.frame}
                  onSeek={(time) => void controller.seekFrame(Math.round(time * controller.fps))}
                />
              </div>
              <TransportControls controller={controller} onHelp={() => setHelpOpen(true)} />
            </>
          ) : null}
        </main>
      </div>
      <HelpDialog open={helpOpen} onClose={() => setHelpOpen(false)} />
    </div>
  );
}
