export type Project = {
  id: string;
  name: string;
  description: string;
  source_lang: string;
  target_langs: string[];
  subtitles: boolean;
  output_type: 'video' | 'audio';
  start_time: number | null;
  end_time: number | null;
  source_url: string | null;
  video_filename: string | null;
  video_size: number | null;
  has_video: boolean;
  last_job_id: string | null;
  created_at: string;
  updated_at: string;
};

export type ProjectSettings = Partial<
  Pick<
    Project,
    'name' | 'description' | 'source_lang' | 'target_langs' | 'subtitles' | 'output_type' | 'start_time' | 'end_time'
  >
>;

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
  listProjects: () => request<Project[]>('/api/projects'),
  getProject: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (body: ProjectSettings & { name: string }) =>
    request<Project>('/api/projects', json('POST', body)),
  updateProject: (id: string, body: ProjectSettings) =>
    request<Project>(`/api/projects/${id}`, json('PATCH', body)),
  deleteProject: (id: string) => request<{ message: string }>(`/api/projects/${id}`, { method: 'DELETE' }),
  uploadVideo: (id: string, file: File) => {
    const fd = new FormData();
    fd.append('video', file);
    return request<Project>(`/api/projects/${id}/video`, { method: 'POST', body: fd });
  },
  convert: (id: string) =>
    request<{ job_id: string; status: string }>(`/api/projects/${id}/convert`, { method: 'POST' }),
};
