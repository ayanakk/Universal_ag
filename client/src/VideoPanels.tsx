import React, { useEffect, useRef, useState } from 'react';
import { api, type Project, type UrlInfo, type VideoRange } from './api';

const clock = (s: number) => {
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`
    : `${m}:${String(sec).padStart(2, '0')}`;
};

const MIN_KEEP = 0.5;

type BarProps = {
  duration: number;
  start: number;
  end: number;
  onChange: (start: number, end: number) => void;
  /** Called with the time under the handle being dragged, to show that frame. */
  onScrub?: (t: number) => void;
  /** Reads the player's current time, for the "set to now" buttons. */
  getCurrent?: () => number | null;
  disabled?: boolean;
};

/** Pick the part to keep by dragging two handles along the video's length. */
export function TrimBar({ duration, start, end, onChange, onScrub, getCurrent, disabled }: BarProps) {
  const bar = useRef<HTMLDivElement>(null);
  const timeAt = (clientX: number) => {
    const r = bar.current!.getBoundingClientRect();
    return Math.min(duration, Math.max(0, ((clientX - r.left) / r.width) * duration));
  };
  const set = (which: 'start' | 'end', t: number) => {
    if (which === 'start') {
      const v = Math.min(t, end - MIN_KEEP);
      onChange(Math.max(0, v), end);
      onScrub?.(Math.max(0, v));
    } else {
      const v = Math.max(t, start + MIN_KEEP);
      onChange(start, Math.min(duration, v));
      onScrub?.(Math.min(duration, v));
    }
  };
  const drag = (which: 'start' | 'end') => (e: React.PointerEvent) => {
    if (disabled) return;
    e.preventDefault();
    const target = e.currentTarget as HTMLElement;
    target.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => set(which, timeAt(ev.clientX));
    const up = () => {
      target.removeEventListener('pointermove', move);
      target.removeEventListener('pointerup', up);
    };
    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', up);
  };
  const key = (which: 'start' | 'end') => (e: React.KeyboardEvent) => {
    const step = e.shiftKey ? 5 : 0.5;
    const dir = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0;
    if (!dir || disabled) return;
    e.preventDefault();
    set(which, (which === 'start' ? start : end) + dir * step);
  };
  const pct = (t: number) => `${(t / duration) * 100}%`;
  const now = (which: 'start' | 'end') => {
    const t = getCurrent?.();
    if (t !== null && t !== undefined) set(which, t);
  };

  return (
    <div className="trimbar" data-disabled={disabled ? 'yes' : 'no'}>
      <div className="trimbar-times">
        <span>Start <b>{clock(start)}</b></span>
        <span>Keeping <b>{clock(end - start)}</b> of {clock(duration)}</span>
        <span>End <b>{clock(end)}</b></span>
      </div>
      <div className="trimbar-track" ref={bar}>
        <div className="trimbar-keep" style={{ left: pct(start), width: `${((end - start) / duration) * 100}%` }} />
        {(['start', 'end'] as const).map((w) => (
          <div
            key={w}
            className="trimbar-handle"
            role="slider"
            tabIndex={disabled ? -1 : 0}
            aria-label={w === 'start' ? 'Start of the part to keep' : 'End of the part to keep'}
            aria-valuemin={0}
            aria-valuemax={duration}
            aria-valuenow={w === 'start' ? start : end}
            style={{ left: pct(w === 'start' ? start : end) }}
            onPointerDown={drag(w)}
            onKeyDown={key(w)}
          />
        ))}
      </div>
      {getCurrent && (
        <div className="trimbar-now">
          <button type="button" className="again" disabled={disabled} onClick={() => now('start')}>
            Start here
          </button>
          <button type="button" className="again" disabled={disabled} onClick={() => now('end')}>
            End here
          </button>
          <span className="readout">Drag the handles, or play the video and use these.</span>
        </div>
      )}
    </div>
  );
}

const sizeText = (bytes: number | null) =>
  bytes ? `${bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + ' GB' : Math.round(bytes / 1e6) + ' MB'}` : '';

/** The range as the server wants it: only what differs from the whole video. */
const toRange = (start: number, end: number, duration: number): VideoRange => ({
  ...(start > 0.05 ? { start } : {}),
  ...(end < duration - 0.05 ? { end } : {}),
});

type AddProps = {
  project: Project;
  onAdded: (p: Project) => void;
  onCancel?: () => void;
};

/** Add (or replace) the project's video: upload a file or paste a link, optionally
 *  saving only a part of it. */
export function AddVideo({ project, onAdded, onCancel }: AddProps) {
  const [tab, setTab] = useState<'upload' | 'link'>('upload');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [fileDuration, setFileDuration] = useState<number | null>(null);
  const [url, setUrl] = useState('');
  const [info, setInfo] = useState<UrlInfo | null>(null);
  const [height, setHeight] = useState<number | ''>('');
  const [looking, setLooking] = useState(false);
  const [part, setPart] = useState(false);
  const [range, setRange] = useState<[number, number]>([0, 0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [over, setOver] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const previewRef = useRef<HTMLVideoElement>(null);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => () => { abort.current?.abort(); }, []);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);

  const total = tab === 'upload' ? fileDuration : info?.duration ?? null;

  const resetPart = (duration: number | null) => {
    setPart(false);
    setRange([0, duration ?? 0]);
  };

  const choose = (f: File | null) => {
    setFile(f);
    setPreview(f ? URL.createObjectURL(f) : null);
    setFileDuration(null);
    resetPart(null);
    setError(null);
  };

  const lookUp = async () => {
    setLooking(true);
    setError(null);
    try {
      const got = await api.videoUrlInfo(project.id, url.trim());
      setInfo(got);
      setHeight(got.qualities.find((q) => q.height <= 1080)?.height ?? got.qualities[0]?.height ?? '');
      resetPart(got.duration);
    } catch (e: any) {
      setInfo(null);
      setError(e.message || 'Could not read that link');
    } finally {
      setLooking(false);
    }
  };

  const ready = tab === 'upload' ? !!file : !!info;

  const submit = async () => {
    setBusy(true);
    setError(null);
    const r = part && total ? toRange(range[0], range[1], total) : {};
    const ctl = new AbortController();
    abort.current = ctl;
    try {
      const updated =
        tab === 'upload'
          ? await api.uploadVideo(project.id, file!, r)
          : await api.addVideoFromUrl(project.id, url.trim(), r, height || undefined, ctl.signal);
      onAdded(updated);
    } catch (e: any) {
      if (e.name !== 'AbortError') setError(e.message || 'Could not save the video');
      setBusy(false);
    }
  };

  const partBlock = total ? (
    <>
      <label className="check">
        <input type="checkbox" checked={part} disabled={busy} onChange={(e) => setPart(e.target.checked)} />
        <span>Save only part of the video</span>
      </label>
      {part && (
        <TrimBar
          duration={total}
          start={range[0]}
          end={range[1]}
          onChange={(s, e) => setRange([s, e])}
          onScrub={tab === 'upload' ? (t) => { if (previewRef.current) previewRef.current.currentTime = t; } : undefined}
          getCurrent={tab === 'upload' ? () => previewRef.current?.currentTime ?? null : undefined}
          disabled={busy}
        />
      )}
    </>
  ) : null;

  return (
    <section className="addvideo">
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <div className="modes">
          <button type="button" className="mode" aria-pressed={tab === 'upload'} disabled={busy}
            onClick={() => { setTab('upload'); setError(null); }}>Upload</button>
          <button type="button" className="mode" aria-pressed={tab === 'link'} disabled={busy}
            onClick={() => { setTab('link'); setError(null); }}>Link</button>
        </div>
        {onCancel && (
          <button type="button" className="again" onClick={onCancel} disabled={busy} style={{ marginLeft: 'auto' }}>
            Cancel
          </button>
        )}
      </div>

      <input ref={inputRef} type="file" accept="video/*" hidden
        onChange={(e) => { const f = e.target.files?.[0]; if (f) choose(f); e.target.value = ''; }} />

      {tab === 'upload' && !file && (
        <button
          type="button"
          className={`dropzone ${over ? 'over' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault(); setOver(false);
            const f = e.dataTransfer.files[0];
            if (f && f.type.startsWith('video/')) choose(f);
          }}
          onClick={() => inputRef.current?.click()}
        >
          <svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="17 8 12 3 7 8" />
            <line x1="12" y1="3" x2="12" y2="15" />
          </svg>
          <strong>Drop a video here</strong>
          <em>or click to browse</em>
          <span className="filetypes">mp4 · mov · avi · mkv · webm</span>
        </button>
      )}

      {tab === 'upload' && file && (
        <div className="addvideo-staged">
          <video ref={previewRef} src={preview ?? undefined} controls
            onLoadedMetadata={(e) => {
              const d = e.currentTarget.duration;
              setFileDuration(d);
              setRange([0, d]);
            }} />
          <div className="readout">
            {file.name} · {(file.size / (1024 * 1024)).toFixed(1)} MB
            {fileDuration !== null && ` · total length ${clock(fileDuration)}`}
            {!busy && (
              <button type="button" className="linkish" onClick={() => choose(null)}> · choose another</button>
            )}
          </div>
          {partBlock}
        </div>
      )}

      {tab === 'link' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div className="linkfield">
            <input type="url" placeholder="https://…" aria-label="Video link" value={url}
              onChange={(e) => { setUrl(e.target.value); setInfo(null); }}
              onKeyDown={(e) => { if (e.key === 'Enter' && url.trim() && !info) lookUp(); }}
              disabled={busy} />
          </div>
          {!info && (
            <div>
              <button type="button" className="go" onClick={lookUp} disabled={looking || !url.trim()}>
                {looking ? 'Looking up…' : 'Look up video'}
              </button>
            </div>
          )}
          <p className="readout">YouTube and most video sites work. The video is downloaded and saved in this project (up to 500 MB).</p>
          {info && (
            <div className="addvideo-staged">
              <div className="readout">
                <b>{info.title}</b> · {info.platform}
                {info.duration !== null && ` · total length ${clock(info.duration)}`}
              </div>
              {info.qualities.length > 0 && (
                <label className="field" style={{ maxWidth: 260 }}>
                  <span>Resolution</span>
                  <select value={height} disabled={busy} onChange={(e) => setHeight(Number(e.target.value))}>
                    {info.qualities.map((q) => (
                      <option key={q.height} value={q.height}>
                        {q.height}p{q.size ? ` · about ${sizeText(q.size)}` : ''}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {partBlock}
            </div>
          )}
        </div>
      )}

      {error && <p className="readout bad">{error}</p>}

      {ready && (
        <div style={{ display: 'flex', gap: 10, alignItems: 'stretch' }}>
          <button type="button" className="go" onClick={submit} disabled={busy} style={{ flex: 1 }}>
            {busy
              ? tab === 'link' ? 'Downloading…' : part ? 'Uploading and trimming…' : 'Uploading…'
              : tab === 'link' ? 'Download & save' : 'Save to project'}
          </button>
          {busy && (
            <button type="button" className="again"
              onClick={() => abort.current?.abort()}>
              Cancel {tab === 'link' ? 'download' : 'upload'}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

type TrimProps = {
  project: Project;
  duration: number | null;
  getCurrent: () => number | null;
  /** Show this time in the main player while a handle is dragged. */
  onScrub: (t: number) => void;
  onTrimmed: (p: Project) => void;
  onClose: () => void;
};

/** Trim the already-saved video by dragging along it. This replaces the saved file. */
export function TrimPanel({ project, duration, getCurrent, onScrub, onTrimmed, onClose }: TrimProps) {
  const [range, setRange] = useState<[number, number]>([0, duration ?? 0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const r = duration ? toRange(range[0], range[1], duration) : {};
  const whole = r.start === undefined && r.end === undefined;

  const submit = async () => {
    if (!window.confirm(
      'Trim the saved video? The parts you cut are deleted from this project, ' +
      'and its transcript is cleared (it no longer matches).'
    )) return;
    setBusy(true);
    setError(null);
    try {
      onTrimmed(await api.trimVideo(project.id, r));
    } catch (e: any) {
      setError(e.message || 'Could not trim the video');
      setBusy(false);
    }
  };

  return (
    <section className="addvideo">
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <p className="row-label" style={{ margin: 0 }}>
          Trim saved video{duration !== null && ` · total length ${clock(duration)}`}
        </p>
        <button type="button" className="again" onClick={onClose} disabled={busy} style={{ marginLeft: 'auto' }}>
          Cancel
        </button>
      </div>
      {duration ? (
        <TrimBar duration={duration} start={range[0]} end={range[1]}
          onChange={(s, e) => setRange([s, e])} onScrub={onScrub} getCurrent={getCurrent} disabled={busy} />
      ) : (
        <p className="readout">Reading the video length…</p>
      )}
      {error && <p className="readout bad">{error}</p>}
      <div>
        <button type="button" className="go" onClick={submit} disabled={busy || whole || !duration}>
          {busy ? 'Trimming…' : 'Trim & save'}
        </button>
      </div>
    </section>
  );
}
