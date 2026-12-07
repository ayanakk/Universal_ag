import React, { useEffect, useState } from 'react';
import { api, type Project } from './api';
import ProjectWorkspace, { COMMON_TARGETS, LANGUAGES, MAX_TARGETS, SOURCE_LANGUAGES } from './ProjectWorkspace';

const langName = (code: string) => SOURCE_LANGUAGES.find((l) => l.code === code)?.name ?? code;

const STATE_MARK = { done: '✓', running: '…', bad: '✕', todo: '○' } as const;

function StatusRow({ label, state, text }: { label: string; state: keyof typeof STATE_MARK; text: string }) {
  return (
    <div className="statusrow" data-state={state}>
      <span className="mark" aria-hidden>{STATE_MARK[state]}</span>
      <b>{label}</b>
      <span>{text}</span>
    </div>
  );
}

function NewProjectForm({ onCreated, onCancel }: { onCreated: (p: Project) => void; onCancel?: () => void }) {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [sourceLang, setSourceLang] = useState('ml');
  const [targets, setTargets] = useState<string[]>(['en']);
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const q = query.trim().toLowerCase();
  const selectable = LANGUAGES.filter((l) => l.code !== sourceLang);
  const matches = (l: { code: string; name: string }) =>
    !q || l.name.toLowerCase().includes(q) || l.code.toLowerCase().startsWith(q);
  const visible = [
    ...selectable.filter((l) => targets.includes(l.code) && matches(l)),
    ...selectable
      .filter((l) => !targets.includes(l.code) && matches(l) && (q !== '' || COMMON_TARGETS.includes(l.code)))
      .slice(0, 30),
  ];

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onCreated(
        await api.createProject({ name, description, source_lang: sourceLang, target_langs: targets })
      );
    } catch (err: any) {
      setError(err.message);
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: 14, maxWidth: 520 }}>
      <label className="field">
        <span>Project name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} required autoFocus maxLength={120} />
      </label>
      <label className="field">
        <span>Description</span>
        <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} />
      </label>
      <label className="field">
        <span>Source language</span>
        <select value={sourceLang} onChange={(e) => {
            setSourceLang(e.target.value);
            setTargets((t) => t.filter((c) => c !== e.target.value));
          }}>
          {SOURCE_LANGUAGES.map((l) => (
            <option key={l.code} value={l.code}>{l.name}</option>
          ))}
        </select>
      </label>
      <div className="targets">
        <div className="targets-head">
          <p className="row-label" style={{ margin: 0 }}>Default target languages</p>
          <span className="targets-count">{targets.length} of {MAX_TARGETS}</span>
        </div>
        <input
          type="search"
          className="langsearch"
          placeholder="Search languages"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search target languages"
        />
        <div className="chipgrid">
          {visible.map((l) => {
            const on = targets.includes(l.code);
            return (
              <button
                key={l.code}
                type="button"
                className="lang-chip"
                aria-pressed={on}
                disabled={!on && targets.length >= MAX_TARGETS}
                onClick={() =>
                  setTargets((prev) =>
                    prev.includes(l.code) ? prev.filter((c) => c !== l.code) : [...prev, l.code]
                  )
                }
              >
                {l.name}
              </button>
            );
          })}
        </div>
        {targets.length === 0 && <p className="readout bad">Pick at least one target language</p>}
        <p className="readout">You can change these later inside the project.</p>
      </div>
      {error && <p className="readout bad">{error}</p>}
      <div style={{ display: 'flex', gap: 10 }}>
        <button type="submit" className="go" disabled={busy || !name.trim() || targets.length === 0}>
          Create project
        </button>
        {onCancel && (
          <button type="button" className="again" onClick={onCancel}>Cancel</button>
        )}
      </div>
    </form>
  );
}

export default function App() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [openId, setOpenId] = useState<string | null>(() => localStorage.getItem('openProject'));
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    api.listProjects().then(setProjects).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const open = (id: string | null) => {
    setOpenId(id);
    if (id) localStorage.setItem('openProject', id);
    else localStorage.removeItem('openProject');
  };

  const current = projects?.find((p) => p.id === openId) ?? null;
  // A remembered project that no longer exists falls back to the list.
  useEffect(() => {
    if (projects && openId && !current) open(null);
  }, [projects, openId, current]);

  const replace = (p: Project) =>
    setProjects((prev) => (prev ? prev.map((x) => (x.id === p.id ? p : x)) : prev));

  const remove = async (p: Project) => {
    if (!window.confirm(`Delete “${p.name}” and its video and dubs?`)) return;
    try {
      await api.deleteProject(p.id);
      setProjects((prev) => prev?.filter((x) => x.id !== p.id) ?? null);
    } catch (e: any) {
      setError(e.message);
    }
  };

  if (current) {
    return (
      <ProjectWorkspace
        key={current.id}
        project={current}
        onBack={() => { open(null); load(); }}
        onProjectChange={replace}
      />
    );
  }

  return (
    <div className="sheet" data-armed="no">
      <header className="masthead">
        <p className="eyebrow">dubbing desk</p>
        <h1 className="lede"><span>Projects</span></h1>
      </header>
      <main style={{ padding: '24px 32px', display: 'flex', flexDirection: 'column', gap: 20 }}>
        {error && <p className="readout bad">{error}</p>}
        {projects === null ? (
          <p className="readout">Loading…</p>
        ) : creating || projects.length === 0 ? (
          <>
            {projects.length === 0 && <p className="readout">No projects yet — create your first.</p>}
            <NewProjectForm
              onCreated={(p) => { setProjects([p, ...projects]); setCreating(false); open(p.id); }}
              onCancel={projects.length ? () => setCreating(false) : undefined}
            />
          </>
        ) : (
          <>
            <div><button type="button" className="go" onClick={() => setCreating(true)}>+ New project</button></div>
            <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))' }}>
              {projects.map((p) => (
                <div
                  key={p.id}
                  style={{ border: '1px solid var(--rule)', borderRadius: 8, padding: 16, display: 'flex', flexDirection: 'column', gap: 6 }}
                >
                  <b>{p.name}</b>
                  {p.description && <span style={{ opacity: 0.7, fontSize: 13 }}>{p.description}</span>}
                  <span className="readout">
                    {langName(p.source_lang)} → {p.target_langs.map(langName).join(', ')}
                  </span>
                  <span className="readout">
                    {p.has_video ? `🎞 ${p.video_filename}` : 'No video yet'}
                  </span>
                  <div className="statusrows">
                    <StatusRow label="Video" state={p.has_video ? 'done' : 'todo'}
                      text={p.has_video ? 'Added' : 'Not added'} />
                    <StatusRow label="Transcript"
                      state={p.transcript_status === 'done' ? 'done' : p.transcript_status === 'running' ? 'running'
                        : p.transcript_status === 'failed' ? 'bad' : 'todo'}
                      text={p.transcript_status === 'done'
                        ? `${p.transcript_langs.map(langName).join(' + ') || 'No speech'}${p.transcript_engine ? ` · ${p.transcript_engine === 'elevenlabs' ? 'ElevenLabs' : 'Whisper'}` : ''}`
                        : p.transcript_status === 'running' ? 'Running…'
                        : p.transcript_status === 'failed' ? 'Failed' : 'Not done'} />
                    <StatusRow label="Dub"
                      state={p.dub_status === 'completed' ? 'done' : p.dub_status === 'running' || p.dub_status === 'awaiting_approval' ? 'running'
                        : p.dub_status === 'failed' ? 'bad' : 'todo'}
                      text={p.dub_status === 'completed' ? `Done${p.dub_langs.length ? ` · ${p.dub_langs.map(langName).join(', ')}` : ''}`
                        : p.dub_status === 'running' ? 'Running…'
                        : p.dub_status === 'awaiting_approval' ? 'Waiting for your approval'
                        : p.dub_status === 'failed' ? 'Failed' : p.dub_status === 'cancelled' ? 'Cancelled' : 'Not started'} />
                  </div>
                  <span className="readout">Updated {new Date(p.updated_at).toLocaleString()}</span>
                  <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
                    <button type="button" className="again" onClick={() => open(p.id)}>Open</button>
                    <button type="button" className="again" onClick={() => remove(p)}
                      style={{ borderColor: 'var(--alert)', color: 'var(--alert)' }}>Delete</button>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </main>
    </div>
  );
}
