import type { components as ApiComponents } from "./generated/api-schema";

type ApiSchemas = ApiComponents["schemas"];

export type DatasetStatus = ApiSchemas["DatasetItem"]["status"];

export interface AppConfig {
  rootName: string;
  readOnly: boolean;
  transcode: ApiSchemas["ConfigResponse"]["transcode"];
  encoder: string;
  version?: string;
}

export interface DatasetSummary {
  id: string;
  name: string;
  relativePath: string;
  version: string;
  episodeCount: number;
  cameraCount: number;
  stateFeatureCount: number;
  status: DatasetStatus;
  error?: string;
}

export interface EpisodeSummary {
  id: string;
  index: number;
  label: string;
  frameCount: number;
  duration: number;
  tasks: string[];
  status: ApiSchemas["EpisodeItem"]["status"];
}

export interface EpisodePage {
  items: EpisodeSummary[];
  offset: number;
  limit: number;
  total: number;
}

export type MediaStatus = ApiSchemas["MediaItem"]["status"];

export interface MediaDescriptor {
  id: string;
  key: string;
  label: string;
  url: string | null;
  mimeType: string;
  codec?: string;
  width?: number;
  height?: number;
  fps?: number;
  frameCount?: number;
  sourceOffset: number;
  sourceEnd?: number;
  duration?: number;
  status: MediaStatus;
  error?: string;
  requiresProxy: boolean;
  displayOnly: boolean;
  kind: "video" | "image_sequence";
}

export interface EpisodeManifest {
  datasetId: string;
  episodeId: string;
  episodeIndex: number;
  fps: number;
  frameCount: number;
  duration: number;
  tasks: string[];
  cameras: MediaDescriptor[];
  warnings: string[];
}

export interface StateDimension {
  name: string;
  values: Array<number | null>;
}

export interface StateFeature {
  key: string;
  label: string;
  dimensions: StateDimension[];
}

export interface StateTimeline {
  timestamps: number[];
  features: StateFeature[];
}

export interface DebugEvent {
  event: string;
  frameIndex: number;
  time: number;
  timestampNs?: string;
  relativeTimestamp?: number;
}

export interface DebugEventTimeline {
  episodeIndex: number;
  episodeLength: number;
  events: DebugEvent[];
  warnings: string[];
}

export type ProxyJobStatus = "queued" | "running" | "ready" | "error";

export interface ProxyJob {
  id: string;
  status: ProxyJobStatus;
  progress: number;
  url?: string;
  error?: string;
  encoder?: string;
}

export interface ApiErrorBody {
  detail?: string | { message?: string };
  message?: string;
}
