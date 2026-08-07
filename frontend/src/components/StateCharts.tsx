import { useEffect, useMemo, useRef, useState, type CSSProperties, type DragEvent } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import type { StateFeature, StateTimeline } from "../types";
import { Icon } from "./Icon";

const COLORS = [
  "#7c8cff", "#32d3a4", "#ffb454", "#f177a8", "#52b7ff", "#c993ff",
  "#e8d44d", "#ff786e", "#65d0df", "#a6df6e", "#e89c60", "#8793c9",
];
const PLOTS_PER_ROW_KEY = "lerobot-viewer.plots-per-row";
const PLOT_ORDER_KEY = "lerobot-viewer.plot-order";
const MIN_PLOTS_PER_ROW = 1;
const MAX_PLOTS_PER_ROW = 4;
const DEFAULT_PLOTS_PER_ROW = 2;

type FeatureKind = "state" | "action" | "extra";
interface TeleoperationRegion { startTime: number; endTime: number }
interface ChartFeature {
  id: string;
  kind: FeatureKind;
  feature: StateFeature;
  timestamps: number[];
}

function storedNumber(key: string, fallback: number): number {
  if (typeof window === "undefined") return fallback;
  try {
    const stored = window.localStorage.getItem(key);
    if (stored === null) return fallback;
    const value = Number(stored);
    return Number.isFinite(value) ? value : fallback;
  } catch { return fallback; }
}

function storedOrder(): string[] {
  if (typeof window === "undefined") return [];
  try {
    const value = JSON.parse(window.localStorage.getItem(PLOT_ORDER_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  } catch { return []; }
}

export function teleoperationRegions(timeline: StateTimeline | null): TeleoperationRegion[] {
  const teleoperation = timeline?.features.find((feature) =>
    ["teleoperated", "teleoperation", "is_teleoperated"].includes(feature.key));
  const values = teleoperation?.dimensions[0]?.values ?? [];
  const timestamps = timeline?.timestamps ?? [];
  const length = Math.min(values.length, timestamps.length);
  const regions: TeleoperationRegion[] = [];
  let start: number | undefined;
  for (let index = 0; index < length; index += 1) {
    const active = (values[index] ?? 0) > 0;
    if (active && start === undefined) start = index;
    if (!active && start !== undefined) {
      regions.push({ startTime: timestamps[start], endTime: timestamps[index] });
      start = undefined;
    }
  }
  if (start !== undefined && length > 0)
    regions.push({ startTime: timestamps[start], endTime: timestamps[length - 1] });
  return regions;
}

function displayFeatureName(feature: StateFeature): string {
  const value = feature.label.replace(/^(?:observation\.state|actions?|cmd_actions)\.?/, "");
  return (value || feature.key).replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const absolute = Math.abs(value);
  if ((absolute > 0 && absolute < 0.001) || absolute >= 10_000) return value.toExponential(3);
  return value.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
}

function Plot({ timestamps, feature, currentTime, visible, regions, onSeek }: {
  timestamps: number[]; feature: StateFeature; currentTime: number; visible: boolean[];
  regions: TeleoperationRegion[]; onSeek: (time: number) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const onSeekRef = useRef(onSeek);
  onSeekRef.current = onSeek;

  useEffect(() => {
    const node = host.current;
    if (!node || !timestamps.length || !feature.dimensions.length) return undefined;
    const options: uPlot.Options = {
      width: Math.max(180, node.clientWidth), height: 176, padding: [12, 12, 0, 0],
      legend: { show: false },
      cursor: { show: true, x: true, y: false, drag: { x: false, y: false, setScale: false }, points: { show: false } },
      scales: { x: { time: false }, y: { auto: true } },
      axes: [
        { font: "14.4px Inter Variable, Inter, sans-serif", stroke: "#747a8c", grid: { stroke: "rgba(123, 130, 151, 0.13)", width: 1 }, ticks: { stroke: "rgba(123, 130, 151, 0.22)", width: 1 }, size: 28, values: (_plot, values) => values.map((value) => `${value.toFixed(1)}s`) },
        { font: "14.4px Inter Variable, Inter, sans-serif", stroke: "#747a8c", grid: { stroke: "rgba(123, 130, 151, 0.13)", width: 1 }, ticks: { stroke: "rgba(123, 130, 151, 0.22)", width: 1 }, size: 58, values: (_plot, values) => values.map((value) => formatValue(value)) },
      ],
      series: [{ label: "Time" }, ...feature.dimensions.map((dimension, index) => ({ label: dimension.name, stroke: COLORS[index % COLORS.length], width: 1.6, show: visible[index] ?? true, points: { show: false }, spanGaps: true }))],
    };
    const length = timestamps.length;
    const aligned: uPlot.AlignedData = [timestamps, ...feature.dimensions.map((dimension) => {
      const values = dimension.values.slice(0, length);
      while (values.length < length) values.push(null);
      return values;
    })];
    const instance = new uPlot(options, aligned, node);
    plot.current = instance;
    const handleClick = (event: MouseEvent) => {
      const bounds = instance.over.getBoundingClientRect();
      const value = instance.posToVal(event.clientX - bounds.left, "x");
      if (Number.isFinite(value)) onSeekRef.current(value);
    };
    instance.over.addEventListener("click", handleClick);
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width > 0) instance.setSize({ width: Math.floor(entry.contentRect.width), height: 176 });
    });
    observer.observe(node);
    return () => { observer.disconnect(); instance.over.removeEventListener("click", handleClick); instance.destroy(); plot.current = null; };
  }, [feature, timestamps]);

  useEffect(() => { visible.forEach((show, index) => plot.current?.setSeries(index + 1, { show })); }, [visible]);
  useEffect(() => {
    if (!plot.current || !Number.isFinite(currentTime)) return;
    plot.current.setCursor({ left: plot.current.valToPos(currentTime, "x"), top: 0 });
  }, [currentTime]);

  const first = timestamps[0] ?? 0;
  const span = Math.max(0.000001, (timestamps[timestamps.length - 1] ?? first) - first);
  return (
    <div className="plot-frame">
      <div className="plot-host" ref={host} />
      <div className="teleoperation-bands" aria-hidden="true">
        {regions.map((region, index) => (
          <span key={`${region.startTime}-${region.endTime}-${index}`} style={{
            left: `${((region.startTime - first) / span) * 100}%`,
            width: `max(2px, ${((region.endTime - region.startTime) / span) * 100}%)`,
          }} />
        ))}
      </div>
    </div>
  );
}

function ChartCard({ timestamps, feature, kind, currentTime, currentFrame, regions, onSeek,
  onDragStart, onDragEnd }: {
  timestamps: number[]; feature: StateFeature; kind: FeatureKind; currentTime: number;
  currentFrame: number; regions: TeleoperationRegion[]; onSeek: (time: number) => void;
  onDragStart: (event: DragEvent<HTMLElement>) => void; onDragEnd: () => void;
}) {
  const [visible, setVisible] = useState(() => feature.dimensions.map(() => true));
  useEffect(() => { setVisible(feature.dimensions.map(() => true)); }, [feature]);
  return (
    <article className={`chart-card ${kind}-chart`}>
      <header className="chart-header">
        <div><p className="chart-key">{feature.key}</p><h3>{displayFeatureName(feature)}</h3></div>
        <div className="chart-card-actions">
          <span className={`feature-kind-badge ${kind}`}>{kind}</span>
          <span className="dimension-count">{feature.dimensions.length}D</span>
          <span className="drag-handle" draggable onDragStart={onDragStart} onDragEnd={onDragEnd}
            role="button" tabIndex={0} aria-label={`Drag to reorder ${displayFeatureName(feature)}`}
            title="Drag to reorder">⠿</span>
        </div>
      </header>
      <Plot timestamps={timestamps} feature={feature} currentTime={currentTime}
        visible={visible} regions={regions} onSeek={onSeek} />
      <div className="chart-legend-area"><div className="chart-legend">
        {feature.dimensions.map((dimension, index) => (
          <button type="button" key={`${dimension.name}-${index}`}
            className={visible[index] ? "visible" : "hidden-series"}
            title="Click to toggle · double-click to isolate"
            onClick={() => setVisible((current) => current.map((value, dimensionIndex) => dimensionIndex === index ? !value : value))}
            onDoubleClick={() => setVisible((current) => current.map((_value, dimensionIndex) => dimensionIndex === index))}>
            <i style={{ background: COLORS[index % COLORS.length] }} />
            <span>{dimension.name}</span><strong>{formatValue(dimension.values[currentFrame])}</strong>
          </button>
        ))}
        {visible.some((value) => !value) && <button type="button" className="show-all-series" onClick={() => setVisible(feature.dimensions.map(() => true))}>Show all</button>}
      </div></div>
    </article>
  );
}

function VirtualChartCard({ card, currentTime, currentFrame, regions, onSeek, dragging,
  onDragStart, onDragEnd, onMoveHere, onDrop }: {
  card: ChartFeature; currentTime: number; currentFrame: number; regions: TeleoperationRegion[];
  onSeek: (time: number) => void; dragging: boolean;
  onDragStart: (event: DragEvent<HTMLElement>) => void; onDragEnd: () => void;
  onMoveHere: () => void; onDrop: () => void;
}) {
  const holder = useRef<HTMLDivElement>(null);
  const [mounted, setMounted] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined" || !holder.current) return undefined;
    const observer = new IntersectionObserver(([entry]) => setMounted(entry.isIntersecting), { rootMargin: "420px 0px" });
    observer.observe(holder.current);
    return () => observer.disconnect();
  }, []);
  return (
    <div className={`virtual-chart ${dragging ? "dragging" : ""}`} ref={holder}
      data-plot-id={card.id} onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = "move"; }}
      onDragEnter={(event) => { event.preventDefault(); onMoveHere(); }}
      onDrop={(event) => { event.preventDefault(); onDrop(); }}>
      {mounted ? <ChartCard timestamps={card.timestamps} feature={card.feature} kind={card.kind}
        currentTime={currentTime} currentFrame={currentFrame} regions={regions} onSeek={onSeek}
        onDragStart={onDragStart} onDragEnd={onDragEnd} /> : <div className="chart-placeholder" />}
    </div>
  );
}

export function StateCharts({ timeline, actionTimeline, extraFeatureTimeline, loading, error,
  actionsLoading = false, actionsError, extraFeaturesLoading = false, extraFeaturesError,
  currentTime, currentFrame, onSeek }: {
  timeline: StateTimeline | null; actionTimeline?: StateTimeline | null;
  extraFeatureTimeline?: StateTimeline | null; loading: boolean; error?: string;
  actionsLoading?: boolean; actionsError?: string; extraFeaturesLoading?: boolean;
  extraFeaturesError?: string; currentTime: number; currentFrame: number;
  onSeek: (time: number) => void;
}) {
  const [plotsPerRow, setPlotsPerRow] = useState(() => Math.max(MIN_PLOTS_PER_ROW,
    Math.min(MAX_PLOTS_PER_ROW, storedNumber(PLOTS_PER_ROW_KEY, DEFAULT_PLOTS_PER_ROW))));
  const cards = useMemo<ChartFeature[]>(() => [
    ...(timeline?.features ?? []).map((feature) => ({ id: `state:${feature.key}`, kind: "state" as const, feature, timestamps: timeline?.timestamps ?? [] })),
    ...(actionTimeline?.features ?? []).map((feature) => ({ id: `action:${feature.key}`, kind: "action" as const, feature, timestamps: actionTimeline?.timestamps ?? [] })),
    ...(extraFeatureTimeline?.features ?? []).map((feature) => ({ id: `extra:${feature.key}`, kind: "extra" as const, feature, timestamps: extraFeatureTimeline?.timestamps ?? [] })),
  ], [actionTimeline, extraFeatureTimeline, timeline]);
  const [order, setOrder] = useState(storedOrder);
  const [dragging, setDragging] = useState<string>();
  const draggingRef = useRef<string>();
  const busy = loading || actionsLoading || extraFeaturesLoading;
  useEffect(() => {
    const ids = cards.map((card) => card.id);
    if (!ids.length) return;
    setOrder((current) => {
      const preferred = current.length ? current : storedOrder();
      return busy
        ? [...preferred, ...ids.filter((id) => !preferred.includes(id))]
        : [...preferred.filter((id) => ids.includes(id)), ...ids.filter((id) => !preferred.includes(id))];
    });
  }, [busy, cards]);
  useEffect(() => { try { window.localStorage.setItem(PLOTS_PER_ROW_KEY, String(plotsPerRow)); } catch { /* optional */ } }, [plotsPerRow]);
  const orderedCards = useMemo(() => {
    const effectiveOrder = order.length ? order : cards.map((card) => card.id);
    return effectiveOrder.map((id) => cards.find((card) => card.id === id))
      .filter((card): card is ChartFeature => Boolean(card));
  }, [cards, order]);
  const regions = useMemo(() => teleoperationRegions(extraFeatureTimeline ?? null), [extraFeatureTimeline]);
  const gridStyle = { "--state-plots-per-row": String(plotsPerRow) } as CSSProperties;
  const swapWith = (target: string) => {
    const source = draggingRef.current;
    if (!source || source === target) return;
    setOrder((current) => {
      const next = [...current];
      const from = next.indexOf(source);
      const to = next.indexOf(target);
      if (from >= 0 && to >= 0) [next[from], next[to]] = [next[to], next[from]];
      try { window.localStorage.setItem(PLOT_ORDER_KEY, JSON.stringify(next)); } catch { /* optional */ }
      return next;
    });
  };

  return (
    <section className="state-section combined-charts-section">
      <div className="section-heading">
        <div><p className="eyebrow">Signals</p><h2>Features over time</h2></div>
        <div className="state-heading-controls">
          {regions.length > 0 && <span className="teleoperation-legend"><i />{regions.length} teleoperation chunks</span>}
          <span className="state-summary">{cards.filter((card) => card.kind === "state").length} state · {cards.filter((card) => card.kind === "action").length} action · {cards.filter((card) => card.kind === "extra").length} extra</span>
          <label className="plot-count-control"><span>Plots per row</span><input type="range"
            min={MIN_PLOTS_PER_ROW} max={MAX_PLOTS_PER_ROW} step={1} value={plotsPerRow}
            onChange={(event) => setPlotsPerRow(Number(event.target.value))}
            aria-label="Plots per row" aria-valuetext={`${plotsPerRow} plots per row`} /><output>{plotsPerRow}</output></label>
        </div>
      </div>
      {(error || actionsError || extraFeaturesError) && <div className="state-message error"><Icon name="warning" /><div><strong>Some signal data is unavailable</strong><span>{error ?? actionsError ?? extraFeaturesError}</span></div></div>}
      {busy && !orderedCards.length ? (
        <div className="charts-skeleton" style={gridStyle}>{[0, 1].map((item) => <div className="chart-placeholder shimmer" key={item} />)}</div>
      ) : !orderedCards.length ? (
        <div className="state-message"><Icon name="activity" /><div><strong>No plottable features</strong><span>No numeric state, action, or extra features were found in this episode.</span></div></div>
      ) : (
        <div className="charts-grid" style={gridStyle}>
          {orderedCards.map((card) => <VirtualChartCard key={card.id} card={card}
            currentTime={currentTime} currentFrame={currentFrame} regions={regions} onSeek={onSeek}
            dragging={dragging === card.id}
            onDragStart={(event) => { draggingRef.current = card.id; setDragging(card.id); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", card.id); }}
            onDragEnd={() => { draggingRef.current = undefined; setDragging(undefined); }}
            onMoveHere={() => swapWith(card.id)}
            onDrop={() => { swapWith(card.id); draggingRef.current = undefined; setDragging(undefined); }} />)}
        </div>
      )}
    </section>
  );
}
