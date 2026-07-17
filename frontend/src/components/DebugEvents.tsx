import { useMemo, type CSSProperties } from "react";
import type { DebugEvent, DebugEventTimeline } from "../types";
import { Icon } from "./Icon";

const EVENT_COLORS = [
  "#7f8fff", "#32d3a4", "#ffb454", "#f177a8",
  "#52b7ff", "#c993ff", "#ff786e", "#65d0df",
];

function displayEventName(value: string): string {
  return value.replaceAll("_", " ").toLocaleLowerCase()
    .replace(/\b\w/g, (letter) => letter.toLocaleUpperCase());
}

function markerTitle(event: DebugEvent): string {
  const parts = [`${displayEventName(event.event)} · frame index ${event.frameIndex}`];
  if (event.relativeTimestamp !== undefined)
    parts.push(`source +${event.relativeTimestamp.toFixed(3)}s`);
  if (event.timestampNs) parts.push(`${event.timestampNs} ns`);
  return parts.join(" · ");
}

export function DebugEvents({
  timeline, loading, error, currentFrame, frameCount, onSeek,
}: {
  timeline: DebugEventTimeline | null;
  loading: boolean;
  error?: string;
  currentFrame: number;
  frameCount: number;
  onSeek: (frameIndex: number) => void;
}) {
  const groups = useMemo(() => {
    const byType = new Map<string, DebugEvent[]>();
    for (const event of timeline?.events ?? []) {
      const events = byType.get(event.event) ?? [];
      events.push(event);
      byType.set(event.event, events);
    }
    return [...byType.entries()].map(([event, events], index) => ({
      event, events, color: EVENT_COLORS[index % EVENT_COLORS.length],
    }));
  }, [timeline]);

  const currentEvents = useMemo(
    () => (timeline?.events ?? []).filter((event) => event.frameIndex === currentFrame),
    [currentFrame, timeline],
  );
  const nearestEvent = useMemo(() => {
    if (!timeline?.events.length || currentEvents.length) return undefined;
    return timeline.events.find((event) => event.frameIndex > currentFrame)
      ?? timeline.events[timeline.events.length - 1];
  }, [currentEvents.length, currentFrame, timeline]);

  if (!loading && !error && (!timeline || (!timeline.events.length && !timeline.warnings.length)))
    return null;

  const denominator = Math.max(1, frameCount - 1);
  const cursorLeft = `${(Math.min(Math.max(currentFrame, 0), denominator) / denominator) * 100}%`;

  return (
    <section className="debug-events-section" aria-label="Key events">
      <div className="debug-events-heading">
        <div><p className="eyebrow">Debug metadata</p><h2>Key events</h2></div>
        {timeline && <span>{timeline.events.length} events · {groups.length} types</span>}
      </div>
      {loading ? (
        <div className="debug-events-skeleton shimmer" />
      ) : error ? (
        <div className="debug-events-message error"><Icon name="warning" /><span>{error}</span></div>
      ) : timeline && timeline.events.length ? (
        <>
          <div className="event-lanes">
            {groups.map((group) => (
              <div className="event-lane" key={group.event}
                style={{ "--event-color": group.color } as CSSProperties}>
                <div className="event-lane-label" title={group.event}>
                  <i /><span>{displayEventName(group.event)}</span><strong>{group.events.length}</strong>
                </div>
                <div className="event-lane-track">
                  <span className="event-playback-cursor" style={{ left: cursorLeft }} />
                  {group.events.map((event, index) => (
                    <button type="button"
                      className={`event-marker ${event.frameIndex === currentFrame ? "active" : ""}`}
                      key={`${event.frameIndex}-${event.timestampNs ?? index}-${index}`}
                      style={{ left: `${(event.frameIndex / denominator) * 100}%` }}
                      onClick={() => onSeek(event.frameIndex)}
                      aria-label={`${displayEventName(event.event)}, frame index ${event.frameIndex}`}
                      title={markerTitle(event)} />
                  ))}
                </div>
              </div>
            ))}
          </div>
          <div className="event-frame-status">
            <span>{currentEvents.length ? "At current frame" : "Nearest event"}</span>
            <div>
              {(currentEvents.length ? currentEvents : nearestEvent ? [nearestEvent] : []).map(
                (event, index) => (
                  <button type="button" key={`${event.event}-${event.frameIndex}-${index}`}
                    onClick={() => onSeek(event.frameIndex)} title={markerTitle(event)}>
                    <i style={{ background: groups.find((group) => group.event === event.event)?.color ?? EVENT_COLORS[0] }} />
                    <span>{displayEventName(event.event)}</span>
                    <strong>Frame index {event.frameIndex}</strong>
                  </button>
                ),
              )}
            </div>
          </div>
        </>
      ) : null}
      {timeline?.warnings.map((warning) => (
        <div className="debug-events-warning" key={warning}>
          <Icon name="warning" /><span>{warning}</span>
        </div>
      ))}
    </section>
  );
}
