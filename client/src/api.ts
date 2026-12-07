export type Project = {
  id: string;
  name: string;
  description: string;
  source_lang: string;
  target_langs: string[];
  spoken_langs: string[];
  dubbing_model: 'v1' | 'v2' | 'tts';
  v1_watermark: boolean;
  tts_model: 'auto' | 'flash' | 'v3';
  voice_consent: boolean;
  subtitles: boolean;
  output_type: 'video' | 'audio';
  start_time: number | null;
  end_time: number | null;
  source_url: string | null;
  video_filename: string | null;
  video_size: number | null;
  has_video: boolean;
  last_job_id: string | null;
  transcript_status: 'none' | 'running' | 'done' | 'failed';
  transcript_engine: string | null;
  transcript_langs: string[];
  dub_status: 'none' | 'running' | 'awaiting_approval' | 'completed' | 'failed' | 'cancelled';
  dub_langs: string[];
  created_at: string;
  updated_at: string;
};

export type ProjectSettings = Partial<
  Pick<
    Project,
    'name' | 'description' | 'source_lang' | 'target_langs' | 'spoken_langs' | 'dubbing_model' | 'v1_watermark' | 'tts_model' | 'voice_consent' | 'subtitles' | 'output_type' | 'start_time' | 'end_time'
  >
>;

export type AnalysisSegment = {
  id: string;
  speaker_id: string | null;
  start_s: number;
  end_s: number;
  source_text: string | null;
  lang: string | null;
  /** 0..1 trust in the text; absent when the engine could not say. */
  confidence?: number | null;
};

export type LangRange = {
  id: string;
  lang: string;
  start: number;
  end: number;
  segment_ids: string[];
  selected: boolean;
};

/** Seconds. Omitted fields mean "from the start" / "to the end". */
export type UrlInfo = {
  title: string;
  duration: number | null;
  platform: string;
  qualities: { height: number; size: number | null }[];
};

/** What would be sent for dubbing, per timeline range. */
export type DubPlan = {
  ranges: { id: string; lang: string; selected: boolean; start: number; end: number; parts: number[][]; seconds: number }[];
  seconds: number; // ticked seconds, as planned
  seconds_with_silence: number; // the same ticked ranges without cutting silence
};

/** One translated (and maybe spoken) line on the dub timeline. */
export type DubLine = {
  id: string;
  start: number;
  end: number;
  source_text: string | null;
  text: string;
  status: 'text' | 'ready' | 'edited' | 'too_long' | 'failed';
  audio_dur: number | null;
  tempo: number;
};
export type DubLang = {
  stage: 'translated' | 'dubbed';
  model: 'tts' | 'v1' | 'v2';
  stale: boolean;
  lines: DubLine[];
  has_track: boolean;
  exports: Record<string, string>;
  characters: number;
};
export type DubView = { status: 'idle' | 'translating' | 'failed'; error: string | null; langs: Record<string, DubLang> };

export type VideoRange = { start?: number; end?: number };

export type Analysis =
  | { status: 'none' }
  | { status: 'running'; error?: null; engine?: string; progress?: { done: number; total: number; eta_s: number | null } }
  | { status: 'failed'; error: string }
  | {
      status: 'done';
      source: 'whisper' | 'import';
      with_text?: boolean;
      engine?: 'whisper' | 'elevenlabs';
      model?: string | null;
      duration: number;
      segments: AnalysisSegment[];
      ranges: LangRange[];
    };

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.detail?.[0]?.msg || `Request failed (${res.status})`);
  return data as T;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

export const api = {
  dubGet: (id: string) => request<DubView>(`/api/projects/${id}/dub`),
  dubTranslate: (id: string) => request<{ status: string }>(`/api/projects/${id}/dub/translate`, { method: 'POST' }),
  dubSpeak: (id: string) => request<{ job_id: string }>(`/api/projects/${id}/dub/speak`, { method: 'POST' }),
  dubEditLine: (id: string, lang: string, line: string, text: string) =>
    request<DubLang>(`/api/projects/${id}/dub/${lang}/lines/${line}`, json('PUT', { text })),
  dubRegenerate: (id: string, lang: string, line: string) =>
    request<{ job_id: string }>(`/api/projects/${id}/dub/${lang}/lines/${line}/regenerate`, { method: 'POST' }),
  dubExport: (id: string, lang: string, format: 'video' | 'audio', subtitles: boolean) =>
    request<{ files: string[] }>(`/api/projects/${id}/dub/${lang}/export`, json('POST', { format, subtitles })),
  dubDiscard: (id: string, lang: string) =>
    request<{ ok: boolean }>(`/api/projects/${id}/dub/${lang}`, { method: 'DELETE' }),
  listProjects: () => request<Project[]>('/api/projects'),
  getProject: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (body: ProjectSettings & { name: string }) =>
    request<Project>('/api/projects', json('POST', body)),
  updateProject: (id: string, body: ProjectSettings) =>
    request<Project>(`/api/projects/${id}`, json('PATCH', body)),
  deleteProject: (id: string) => request<{ message: string }>(`/api/projects/${id}`, { method: 'DELETE' }),
  uploadVideo: (id: string, file: File, range?: VideoRange) => {
    const fd = new FormData();
    fd.append('video', file);
    if (range?.start !== undefined) fd.append('start', String(range.start));
    if (range?.end !== undefined) fd.append('end', String(range.end));
    return request<Project>(`/api/projects/${id}/video`, { method: 'POST', body: fd });
  },
  addVideoFromUrl: (id: string, url: string, range?: VideoRange, height?: number, signal?: AbortSignal) =>
    request<Project>(`/api/projects/${id}/video/url`, {
      ...json('POST', { url, ...range, ...(height ? { height } : {}) }),
      signal,
    }),
  videoUrlInfo: (id: string, url: string) =>
    request<UrlInfo>(`/api/projects/${id}/video/url/info`, json('POST', { url })),
  trimVideo: (id: string, range: VideoRange) =>
    request<Project>(`/api/projects/${id}/video/trim`, json('POST', range)),
  cancelTranscribe: (id: string) =>
    request<Analysis>(`/api/projects/${id}/transcribe/cancel`, { method: 'POST' }),
  getAnalysis: (id: string) => request<Analysis>(`/api/projects/${id}/analysis`),
  transcribe: (id: string, opts: { text: boolean; engine: 'whisper' | 'elevenlabs'; model?: string; min_run?: number }) =>
    request<{ status: string }>(`/api/projects/${id}/transcribe`, json('POST', opts)),
  editRanges: (id: string, edits: { id: string; lang?: string; selected?: boolean }[]) =>
    request<Analysis>(`/api/projects/${id}/analysis/ranges`, json('PUT', edits)),
  editLayout: (id: string, ranges: { start: number; end: number; lang: string; selected: boolean }[]) =>
    request<Analysis>(`/api/projects/${id}/analysis/layout`, json('PUT', ranges)),
  dubPlan: (id: string, skipSilence: boolean) =>
    request<DubPlan>(`/api/projects/${id}/dub-plan?skip_silence=${skipSilence}`),
  /** `sampleS`: only dub the first N seconds, into the first target language (a cheap test). */
  convert: (id: string, sampleS?: number, skipSilence?: boolean) =>
    request<{ job_id: string; status: string }>(
      `/api/projects/${id}/convert`,
      sampleS || skipSilence
        ? json('POST', { ...(sampleS ? { sample_s: sampleS } : {}), ...(skipSilence ? { skip_silence: true } : {}) })
        : { method: 'POST' }),
};
