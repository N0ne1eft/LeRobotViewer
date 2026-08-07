import type {
  ApiErrorBody,
  AppConfig,
  DatasetSummary,
  DebugEventTimeline,
  EpisodeManifest,
  EpisodePage,
  EpisodeSummary,
  MediaDescriptor,
  ProxyJob,
  StateDimension,
  StateFeature,
  StateTimeline,
} from "./types";

const API = "/api/v1";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

const stringValue = (value: unknown, fallback = ""): string =>
  typeof value === "string" ? value : fallback;

const numberValue = (value: unknown, fallback = 0): number => {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
};

const boolValue = (value: unknown, fallback = false): boolean =>
  typeof value === "boolean" ? value : fallback;

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

async function request(path: string, init?: RequestInit): Promise<unknown> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });

  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as ApiErrorBody;
      if (typeof body.detail === "string") message = body.detail;
      else if (body.detail && typeof body.detail === "object" && body.detail.message)
        message = body.detail.message;
      else if (body.message) message = body.message;
    } catch {
      // The HTTP status remains useful for non-JSON failures.
    }
    throw new ApiError(response.status, message);
  }

  if (response.status === 204) return null;
  return response.json();
}

function normalizeDataset(value: unknown): DatasetSummary {
  const item = record(value);
  const rawStatus = stringValue(item.status, item.error ? "error" : "ready");
  return {
    id: stringValue(item.id ?? item.dataset_id),
    name: stringValue(item.name ?? item.label ?? item.relative_path, "Unnamed dataset"),
    relativePath: stringValue(item.relative_path ?? item.path_label ?? item.name, "."),
    version: stringValue(item.version ?? item.codebase_version, "unknown"),
    episodeCount: numberValue(item.episode_count ?? item.total_episodes ?? item.totalEpisodes),
    cameraCount: numberValue(item.camera_count ?? item.total_cameras ?? item.cameraCount),
    stateFeatureCount: numberValue(
      item.state_feature_count ?? item.state_features ?? item.stateFeatureCount,
    ),
    status: rawStatus === "error" ? "error" : rawStatus === "partial" ? "partial" : "ready",
    error: stringValue(item.error) || undefined,
  };
}

function normalizeEpisode(value: unknown): EpisodeSummary {
  const item = record(value);
  const index = numberValue(item.index ?? item.episode_index);
  const taskValues = item.tasks ?? item.task;
  const rawStatus = stringValue(item.status, item.error ? "error" : "ready");
  return {
    id: stringValue(item.id ?? item.episode_id, String(index)),
    index,
    label: stringValue(item.label ?? item.name, `Episode ${index}`),
    frameCount: numberValue(item.frame_count ?? item.length ?? item.frames),
    duration: numberValue(item.duration ?? item.duration_s),
    tasks: typeof taskValues === "string" ? [taskValues] : strings(taskValues),
    status: rawStatus === "error" ? "error" : rawStatus === "partial" ? "partial" : "ready",
  };
}

function normalizeMedia(value: unknown, index: number, manifestFps: number): MediaDescriptor {
  const item = record(value);
  const sourceOffset = numberValue(item.source_offset ?? item.from_timestamp);
  const sourceEndCandidate = item.source_end ?? item.to_timestamp;
  const rawStatus = stringValue(item.status, item.error ? "error" : "ready");
  const key = stringValue(item.key ?? item.feature_key ?? item.name, `camera_${index}`);
  return {
    id: stringValue(item.id ?? item.media_id, key),
    key,
    label: stringValue(item.label ?? item.name, key.replace(/^observation\.images\./, "")),
    url: stringValue(item.url ?? item.media_url ?? item.stream_url) || null,
    mimeType: stringValue(item.mime_type ?? item.content_type, "video/mp4"),
    codec: stringValue(item.codec ?? item.codec_name) || undefined,
    width: numberValue(item.width) || undefined,
    height: numberValue(item.height) || undefined,
    fps: numberValue(item.fps, manifestFps) || undefined,
    frameCount: numberValue(item.frame_count ?? item.frames) || undefined,
    sourceOffset,
    sourceEnd:
      sourceEndCandidate === null || sourceEndCandidate === undefined
        ? undefined
        : numberValue(sourceEndCandidate),
    duration: numberValue(item.duration ?? item.duration_s) || undefined,
    status:
      rawStatus === "missing"
        ? "missing"
        : rawStatus === "unsupported"
          ? "unsupported"
          : rawStatus === "error"
            ? "error"
            : "ready",
    error: stringValue(item.error) || undefined,
    requiresProxy: boolValue(item.requires_proxy ?? item.needs_proxy),
    displayOnly: boolValue(item.display_only ?? item.is_depth),
    kind: stringValue(item.kind ?? item.media_kind) === "image_sequence" ? "image_sequence" : "video",
  };
}

function normalizeManifest(value: unknown): EpisodeManifest {
  const item = record(value);
  const fps = Math.max(0.001, numberValue(item.fps, 30));
  const media = item.cameras ?? item.media ?? item.videos;
  const cameras = Array.isArray(media)
    ? media.slice(0, 8).map((camera, index) => normalizeMedia(camera, index, fps))
    : Object.entries(record(media))
        .slice(0, 8)
        .map(([key, camera], index) => normalizeMedia({ key, ...record(camera) }, index, fps));
  const frameCount = Math.max(0, Math.trunc(numberValue(item.frame_count ?? item.length ?? item.frames)));
  const duration = numberValue(item.duration ?? item.duration_s, frameCount / fps);
  const index = numberValue(item.episode_index ?? item.index);
  return {
    datasetId: stringValue(item.dataset_id),
    episodeId: stringValue(item.episode_id ?? item.id, String(index)),
    episodeIndex: index,
    fps,
    frameCount,
    duration,
    tasks: typeof item.task === "string" ? [item.task] : strings(item.tasks),
    cameras,
    warnings: strings(item.warnings),
  };
}

function normalizeDimension(value: unknown, index: number): StateDimension {
  const item = record(value);
  const rawValues = Array.isArray(value) ? value : item.values ?? item.data;
  return {
    name: stringValue(item.name ?? item.label, `dim_${index}`),
    values: Array.isArray(rawValues)
      ? rawValues.map((entry) => {
          if (entry === null) return null;
          const parsed = numberValue(entry, Number.NaN);
          return Number.isFinite(parsed) ? parsed : null;
        })
      : [],
  };
}

function normalizeFeature(value: unknown, key: string): StateFeature {
  const item = record(value);
  const dimensionsRaw = item.dimensions ?? item.series ?? item.dims ?? item.values;
  let dimensions: StateDimension[] = [];
  if (Array.isArray(dimensionsRaw)) {
    const first = dimensionsRaw[0];
    if (typeof first === "number" || first === null) {
      dimensions = [normalizeDimension({ name: "dim_0", values: dimensionsRaw }, 0)];
    } else {
      dimensions = dimensionsRaw.map(normalizeDimension);
    }
  } else {
    dimensions = Object.entries(record(dimensionsRaw)).map(([name, values], index) =>
      normalizeDimension({ name: name || `dim_${index}`, values }, index),
    );
  }
  return {
    key: stringValue(item.key, key),
    label: stringValue(item.label ?? item.name, key),
    dimensions,
  };
}

function normalizeTimeline(value: unknown): StateTimeline {
  const item = record(value);
  const rawTimestamps = item.timestamps ?? item.time;
  const timestamps = Array.isArray(rawTimestamps)
    ? rawTimestamps.map((entry, index) => numberValue(entry, index))
    : [];
  const rawFeatures = item.features ?? item.states ?? item.series;
  const features = Array.isArray(rawFeatures)
    ? rawFeatures.map((feature, index) =>
        normalizeFeature(feature, stringValue(record(feature).key, `state_${index}`)),
      )
    : Object.entries(record(rawFeatures)).map(([key, feature]) => normalizeFeature(feature, key));
  return { timestamps, features };
}

function normalizeDebugEvents(value: unknown): DebugEventTimeline {
  const item = record(value);
  const rawEvents = Array.isArray(item.events) ? item.events : [];
  return {
    episodeIndex: Math.trunc(numberValue(item.episode_index ?? item.episodeIndex)),
    episodeLength: Math.max(
      0,
      Math.trunc(numberValue(item.episode_length ?? item.episodeLength)),
    ),
    events: rawEvents.flatMap((value) => {
      const event = record(value);
      const name = stringValue(event.event ?? event.type).trim();
      if (!name) return [];
      const rawTimestamp = event.timestamp_ns ?? event.timestampNs;
      const rawRelative = event.relative_timestamp ?? event.relativeTimestamp;
      return [{
        event: name,
        frameIndex: Math.max(0, Math.trunc(numberValue(event.frame_index ?? event.frameIndex))),
        time: Math.max(0, numberValue(event.time)),
        timestampNs:
          typeof rawTimestamp === "string" || typeof rawTimestamp === "number"
            ? String(rawTimestamp)
            : undefined,
        relativeTimestamp:
          rawRelative === null || rawRelative === undefined
            ? undefined
            : numberValue(rawRelative),
      }];
    }),
    warnings: strings(item.warnings),
  };
}

function normalizeProxy(value: unknown): ProxyJob {
  const item = record(value);
  const rawStatus = stringValue(item.status, item.url ?? item.file_url ? "ready" : "queued");
  return {
    id: stringValue(item.id ?? item.job_id),
    status:
      rawStatus === "ready" || rawStatus === "completed"
        ? "ready"
        : rawStatus === "running" || rawStatus === "processing"
          ? "running"
          : rawStatus === "error" || rawStatus === "failed"
            ? "error"
            : "queued",
    progress: Math.max(0, Math.min(1, numberValue(item.progress, rawStatus === "ready" ? 1 : 0))),
    url: stringValue(item.url ?? item.file_url ?? item.media_url) || undefined,
    error: stringValue(item.error ?? item.message) || undefined,
    encoder: stringValue(item.encoder) || undefined,
  };
}

export const api = {
  async getConfig(signal?: AbortSignal): Promise<AppConfig> {
    const item = record(await request("/config", { signal }));
    return {
      rootName: stringValue(item.root_name ?? item.root_label, "Dataset root"),
      readOnly: boolValue(item.read_only, true),
      transcode:
        item.transcode === "never" || item.transcode === "always" ? item.transcode : "auto",
      encoder: stringValue(item.encoder, "auto"),
      version: stringValue(item.version) || undefined,
    };
  },

  async health(signal?: AbortSignal): Promise<void> {
    await request("/health", { signal });
  },

  async listDatasets(signal?: AbortSignal): Promise<DatasetSummary[]> {
    const value = await request("/datasets", { signal });
    const data = Array.isArray(value) ? value : record(value).datasets ?? record(value).items;
    return Array.isArray(data) ? data.map(normalizeDataset) : [];
  },

  async rescanDatasets(signal?: AbortSignal): Promise<DatasetSummary[]> {
    const value = await request("/datasets/rescan", { method: "POST", signal });
    const data = Array.isArray(value) ? value : record(value).datasets ?? record(value).items;
    return Array.isArray(data) ? data.map(normalizeDataset) : [];
  },

  async listEpisodes(
    datasetId: string,
    options: { offset: number; limit: number; search?: string; signal?: AbortSignal },
  ): Promise<EpisodePage> {
    const params = new URLSearchParams({
      offset: String(options.offset),
      limit: String(options.limit),
    });
    if (options.search) params.set("search", options.search);
    const value = await request(`/datasets/${encodeURIComponent(datasetId)}/episodes?${params}`, {
      signal: options.signal,
    });
    const envelope = record(value);
    const rawItems = Array.isArray(value) ? value : envelope.items ?? envelope.episodes;
    const items = Array.isArray(rawItems) ? rawItems.map(normalizeEpisode) : [];
    return {
      items,
      offset: numberValue(envelope.offset, options.offset),
      limit: numberValue(envelope.limit, options.limit),
      total: numberValue(envelope.total ?? envelope.total_count, items.length),
    };
  },

  async getManifest(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<EpisodeManifest> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/manifest`,
      { signal },
    );
    return normalizeManifest(value);
  },

  async getState(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<StateTimeline> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/state`,
      { signal },
    );
    return normalizeTimeline(value);
  },

  async getEvents(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<DebugEventTimeline> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/events`,
      { signal },
    );
    return normalizeDebugEvents(value);
  },

  async getActions(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<StateTimeline> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/actions`,
      { signal },
    );
    return normalizeTimeline(value);
  },

  async getTeleoperation(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<StateTimeline> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/teleoperation`,
      { signal },
    );
    return normalizeTimeline(value);
  },

  async getExtraFeatures(
    datasetId: string,
    episodeId: string | number,
    signal?: AbortSignal,
  ): Promise<StateTimeline> {
    const value = await request(
      `/datasets/${encodeURIComponent(datasetId)}/episodes/${encodeURIComponent(episodeId)}/extra-features`,
      { signal },
    );
    return normalizeTimeline(value);
  },

  async startProxy(
    datasetId: string,
    episodeId: string | number,
    mediaId: string,
    signal?: AbortSignal,
  ): Promise<ProxyJob> {
    const value = await request("/proxies", {
      method: "POST",
      signal,
      body: JSON.stringify({
        dataset_id: datasetId,
        episode_id: episodeId,
        media_id: mediaId,
      }),
    });
    return normalizeProxy(value);
  },

  async getProxy(jobId: string, signal?: AbortSignal): Promise<ProxyJob> {
    return normalizeProxy(await request(`/proxies/${encodeURIComponent(jobId)}`, { signal }));
  },
};
