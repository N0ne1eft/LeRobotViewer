import { useEffect, useRef, useState } from "react";
import type { DatasetSummary, EpisodeSummary } from "../types";
import { Icon } from "./Icon";

const ROW_HEIGHT = 80;
const OVERSCAN = 5;

function formatDuration(duration: number): string {
  if (!Number.isFinite(duration) || duration <= 0) return "—";
  const minutes = Math.floor(duration / 60);
  const seconds = Math.floor(duration % 60);
  return minutes > 0 ? `${minutes}:${String(seconds).padStart(2, "0")}` : `${duration.toFixed(1)}s`;
}

export function EpisodeSidebar({
  dataset,
  episodes,
  total,
  selectedId,
  query,
  loading,
  loadingMore,
  error,
  onQueryChange,
  onSelect,
  onLoadMore,
}: {
  dataset: DatasetSummary | null;
  episodes: EpisodeSummary[];
  total: number;
  selectedId: string | null;
  query: string;
  loading: boolean;
  loadingMore: boolean;
  error?: string;
  onQueryChange: (value: string) => void;
  onSelect: (episode: EpisodeSummary) => void;
  onLoadMore: () => void;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(500);

  useEffect(() => {
    const node = viewportRef.current;
    if (!node) return undefined;
    const observer = new ResizeObserver(([entry]) => setViewportHeight(entry.contentRect.height));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setScrollTop(0);
    if (viewportRef.current) viewportRef.current.scrollTop = 0;
  }, [dataset?.id, query]);

  const start = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  const end = Math.min(
    episodes.length,
    Math.ceil((scrollTop + viewportHeight) / ROW_HEIGHT) + OVERSCAN,
  );
  const visible = episodes.slice(start, end);

  return (
    <aside className="episode-sidebar" aria-label="Episodes">
      <div className="episode-header">
        <div>
          <p className="eyebrow">Dataset</p>
          <h2>{dataset?.name ?? "Select a dataset"}</h2>
        </div>
        {dataset && <span className="version-badge">{dataset.version}</span>}
      </div>
      {dataset && (
        <>
          <label className="search-field episode-search">
            <Icon name="search" />
            <input
              type="search"
              value={query}
              onChange={(event) => onQueryChange(event.target.value)}
              placeholder="Episode or task"
              aria-label="Search episodes"
            />
          </label>
          <div className="episode-count">
            <span>{total.toLocaleString()} episodes</span>
            {query && <span>Filtered</span>}
          </div>
        </>
      )}
      {!dataset ? (
        <div className="episode-empty">
          <span className="empty-icon"><Icon name="arrow-left" /></span>
          <strong>Choose a dataset</strong>
          <span>Browse folders in the left sidebar to begin.</span>
        </div>
      ) : loading ? (
        <div className="episode-empty"><span className="loader" /><span>Loading episodes…</span></div>
      ) : error ? (
        <div className="episode-empty error"><Icon name="warning" /><strong>Episodes unavailable</strong><span>{error}</span></div>
      ) : episodes.length === 0 ? (
        <div className="episode-empty"><strong>No episodes found</strong><span>Try a different search.</span></div>
      ) : (
        <div
          className="episode-viewport"
          ref={viewportRef}
          onScroll={(event) => {
            const node = event.currentTarget;
            setScrollTop(node.scrollTop);
            if (
              node.scrollHeight - node.scrollTop - node.clientHeight < ROW_HEIGHT * 4 &&
              episodes.length < total &&
              !loadingMore
            ) {
              onLoadMore();
            }
          }}
        >
          <div className="episode-window" style={{ height: episodes.length * ROW_HEIGHT }}>
            {visible.map((episode, offset) => (
              <button
                type="button"
                key={episode.id}
                className={`episode-row ${episode.id === selectedId ? "selected" : ""}`}
                style={{ top: (start + offset) * ROW_HEIGHT }}
                onClick={() => onSelect(episode)}
              >
                <span className="episode-number">{String(episode.index).padStart(3, "0")}</span>
                <span className="episode-copy">
                  <span className="episode-title">{episode.label}</span>
                  <span className="episode-task">{episode.tasks[0] ?? "No task metadata"}</span>
                  <span className="episode-stats">
                    {episode.frameCount.toLocaleString()} frames <i /> {formatDuration(episode.duration)}
                  </span>
                </span>
                <Icon name="chevron-right" />
              </button>
            ))}
          </div>
          {loadingMore && <div className="load-more"><span className="loader" />Loading more</div>}
        </div>
      )}
    </aside>
  );
}
