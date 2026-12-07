import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, type Analysis, type DubPlan, type LangRange } from './api';

type Props = {
  projectId: string;
  /** Current playback position of the project's video, in seconds. */
  currentTime: number;
  /** Fallback length until the analysis reports one. */
  videoDuration: number | null;
  onSeek: (seconds: number) => void;
  langName: (code: string) => string;
  langOptions: { code: string; name: string }[];
  /** Languages spoken in the video; transcription picks only among these. Empty = any. */
  spokenLangs: string[];
  onSpokenChange: (langs: string[]) => void;
  /** The video player, shown top-left of the stage. */
  player: React.ReactNode;
  /** Reports what is ticked for dubbing (null until there is a transcript). */
  onSelection?: (s: Selection | null) => void;
  /** Stretches the player should jump over (unticked ranges); empty when everything plays. */
  onSkipRanges?: (ranges: { start: number; end: number }[]) => void;
  /** Price of one minute of dubbing into one language, for the cost tags. */
  costPerMin: { credits: number; usd: number };
  /** How many target languages each dubbed minute is billed for. */
  targetCount: number;
};

export type Selection = {
  seconds: number; // ticked seconds
  count: number; // ticked ranges
  total: number; // all ranges
  all: boolean; // everything ticked: the whole video is dubbed as before
  skipSilence: boolean; // long pauses are cut out of the ticked ranges
};

/** ElevenLabs lists Scribe at about this price per hour of audio; plans differ, so it is an estimate. */
const SCRIBE_USD_PER_HOUR = 0.4;

/** Lines the speech model was not sure about are shown greyed out. Keep in step with LOW_CONFIDENCE (server). */
const LOW_CONFIDENCE = 0.5;
const isLow = (c?: number | null) => c != null && c < LOW_CONFIDENCE;

const MIN_PART = 0.5; // a range cannot be shorter than this when edited

/** "90", "1:30" or "1:02:03" (decimals allowed) -> seconds, or NaN. */
function parseClock(text: string): number {
  const t = text.trim();
  const parts = t.split(':');
  if (!t || parts.length > 3 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) return NaN;
  return parts.reduce((total, p) => total * 60 + Number(p), 0);
}

const money = (usd: number) => (usd < 0.01 ? 'less than $0.01' : `$${usd.toFixed(2)}`);

const PALETTE = ['#2733de', '#1f8a5b', '#c0661a', '#8a2fb0', '#b0264f', '#0f7f8c', '#6b7a1c'];
const UNKNOWN_COLOR = '#8b929b';

const clock = (s: number) => {
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
};

/** "+ Add language" button that opens a searchable list. */
function AddLanguage({ options, disabled, onPick }: {
  options: { code: string; name: string }[];
  disabled?: boolean;
  onPick: (code: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('pointerdown', away);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('keydown', esc); };
  }, [open]);

  const needle = q.trim().toLowerCase();
  const shown = options.filter((l) => !needle || l.name.toLowerCase().includes(needle) || l.code.startsWith(needle));
  const pick = (code: string) => { onPick(code); setQ(''); setOpen(false); };

  return (
    <div className="addlang" ref={box}>
      <button type="button" className="addlang-btn" disabled={disabled} aria-expanded={open}
        onClick={() => setOpen((o) => !o)}>
        <span aria-hidden>+</span> Add language
      </button>
      {open && (
        <div className="addlang-pop" role="listbox">
          <input autoFocus className="langsearch" placeholder="Search languages" value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && shown[0]) pick(shown[0].code); }} />
          <div className="addlang-list">
            {shown.length === 0 && <span className="readout" style={{ padding: 8 }}>No match</span>}
            {shown.map((l) => (
              <button key={l.code} type="button" role="option" aria-selected={false} onClick={() => pick(l.code)}>
                <span>{l.name}</span><em>{l.code}</em>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export default function LanguageTimeline({
  projectId, currentTime, videoDuration, onSeek, langName, langOptions, spokenLangs, onSpokenChange, player, onSelection, onSkipRanges, costPerMin, targetCount,
}: Props) {
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [error, setError] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      setAnalysis(await api.getAnalysis(projectId));
    } catch (e: any) {
      setError(e.message);
    }
  }, [projectId]);

  useEffect(() => { load(); }, [load]);

  // Transcription runs in the background on the server; poll until it settles.
  useEffect(() => {
    if (analysis?.status !== 'running') return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [analysis?.status, load]);

  // Count the estimate down between polls so it doesn't jump every two seconds.
  const progress = analysis?.status === 'running' ? analysis.progress : undefined;
  const [now, setNow] = useState(Date.now());
  const stamp = useRef(Date.now());
  useEffect(() => { stamp.current = Date.now(); setNow(Date.now()); }, [progress?.done, progress?.eta_s]);
  useEffect(() => {
    if (!progress) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [!!progress]);
  const left =
    progress?.eta_s != null ? Math.max(0, progress.eta_s - Math.round((now - stamp.current) / 1000)) : null;

  // Language timeline only (no transcript text) is the faster, safer default for weak models.
  const [withText, setWithText] = useState(() => localStorage.getItem('transcribeText') === 'yes');
  const chooseText = (v: boolean) => { setWithText(v); localStorage.setItem('transcribeText', v ? 'yes' : 'no'); };

  const [engine, setEngine] = useState<'whisper' | 'elevenlabs'>(
    () => (localStorage.getItem('transcribeEngine') === 'elevenlabs' ? 'elevenlabs' : 'whisper'));
  const [whisperModel, setWhisperModel] = useState(() => localStorage.getItem('whisperModel') || 'small');
  const chooseEngine = (v: 'whisper' | 'elevenlabs') => { setEngine(v); localStorage.setItem('transcribeEngine', v); };
  const chooseModel = (v: string) => { setWhisperModel(v); localStorage.setItem('whisperModel', v); };

  const [minRun, setMinRun] = useState(() => Number(localStorage.getItem('minRun') ?? '5'));
  const chooseMinRun = (v: number) => { setMinRun(v); localStorage.setItem('minRun', String(v)); };

  const start = async () => {
    setError(null);
    setUndoStack([]);
    setRedoStack([]);
    setAnalysis({ status: 'running' });
    try {
      await api.transcribe(projectId, {
        text: withText, engine, min_run: minRun, ...(engine === 'whisper' ? { model: whisperModel } : {}),
      });
    } catch (e: any) {
      setError(e.message);
      load();
    }
  };

  const [cancelling, setCancelling] = useState(false);
  const cancel = async () => {
    setCancelling(true);
    try {
      setAnalysis(await api.cancelTranscribe(projectId));
    } catch (e: any) {
      setError(e.message);
      load();
    } finally {
      setCancelling(false);
    }
  };

  // ---- undo / redo of timeline edits (moves, splits, merges, relabels) ----
  const [undoStack, setUndoStack] = useState<LangRange[][]>([]);
  const [redoStack, setRedoStack] = useState<LangRange[][]>([]);
  const remember = () => {
    if (analysis?.status !== 'done') return;
    const snapshot = analysis.ranges;
    setUndoStack((u) => [...u.slice(-49), snapshot]);
    setRedoStack([]);
  };
  const undo = () => {
    if (analysis?.status !== 'done' || undoStack.length === 0) return;
    const snapshot = undoStack[undoStack.length - 1];
    setUndoStack((u) => u.slice(0, -1));
    setRedoStack((r) => [...r, analysis.ranges]);
    saveLayout(snapshot, false);
  };
  const redo = () => {
    if (analysis?.status !== 'done' || redoStack.length === 0) return;
    const snapshot = redoStack[redoStack.length - 1];
    setRedoStack((r) => r.slice(0, -1));
    setUndoStack((u) => [...u, analysis.ranges]);
    saveLayout(snapshot, false);
  };
  const historyRef = useRef({ undo, redo });
  historyRef.current = { undo, redo };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const k = e.key.toLowerCase();
      if (k === 'z' && !e.shiftKey) { e.preventDefault(); historyRef.current.undo(); }
      else if ((k === 'z' && e.shiftKey) || k === 'y') { e.preventDefault(); historyRef.current.redo(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const relabel = async (range: LangRange, lang: string) => {
    remember();
    try {
      setAnalysis(await api.editRanges(projectId, [{ id: range.id, lang }]));
    } catch (e: any) {
      setError(e.message);
    }
  };

  // ---- editing the timeline: move a boundary, split at the playhead, merge ----
  const saveLayout = async (ranges: LangRange[], record = true) => {
    if (analysis?.status !== 'done') return;
    if (record) remember();
    const prev = analysis;
    setAnalysis({ ...analysis, ranges }); // optimistic; rolled back if the save fails
    try {
      setAnalysis(await api.editLayout(
        projectId, ranges.map((r) => ({ start: r.start, end: r.end, lang: r.lang, selected: r.selected }))));
    } catch (e: any) {
      setAnalysis(prev);
      setError(e.message);
    }
  };
  /** Ranges with the boundary after index i moved to `at` (clamped), or null if unchanged. */
  const withBoundary = (ranges: LangRange[], i: number, at: number): LangRange[] | null => {
    const a = ranges[i], b = ranges[i + 1];
    if (!a || !b) return null;
    const t = Math.min(b.end - MIN_PART, Math.max(a.start + MIN_PART, at));
    if (Math.abs(t - a.end) < 0.01) return null;
    return ranges.map((r, k) => (k === i ? { ...r, end: t } : k === i + 1 ? { ...r, start: t } : r));
  };
  const [dragB, setDragB] = useState<{ i: number; at: number } | null>(null);
  const boundaryDown = (i: number) => (e: React.PointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    const el = e.currentTarget as HTMLElement;
    el.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => {
      const at = timeAt(ev.clientX);
      setDragB({ i, at });
      latest.current.onSeek(at);
    };
    const up = (ev: PointerEvent) => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerup', up);
      setDragB(null);
      if (analysis?.status === 'done') {
        const next = withBoundary(analysis.ranges, i, timeAt(ev.clientX));
        if (next) saveLayout(next);
      }
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
  };
  const setStart = (i: number, text: string) => {
    if (analysis?.status !== 'done') return;
    const t = parseClock(text);
    if (Number.isNaN(t)) { setError('Enter a time like 1:30 or 90'); return; }
    setError(null);
    const next = withBoundary(analysis.ranges, i - 1, t);
    if (next) saveLayout(next);
  };
  const splitAt = (i: number) => {
    if (analysis?.status !== 'done') return;
    const r = analysis.ranges[i];
    const t = currentTime;
    if (t < r.start + MIN_PART || t > r.end - MIN_PART) {
      setError('Move the video to a point inside this part first (at least half a second from its edges).');
      return;
    }
    setError(null);
    saveLayout([...analysis.ranges.slice(0, i), { ...r, end: t }, { ...r, id: `${r.id}b`, start: t },
      ...analysis.ranges.slice(i + 1)]);
  };
  const mergeInto = (i: number) => {
    // Absorb range i into its neighbour: the one before it, or the next for the first range.
    if (analysis?.status !== 'done' || analysis.ranges.length < 2) return;
    const rs = analysis.ranges;
    const j = i > 0 ? i - 1 : 1;
    const keep = rs[j];
    const merged = { ...keep, start: Math.min(keep.start, rs[i].start), end: Math.max(keep.end, rs[i].end) };
    saveLayout(rs.filter((_, k) => k !== i).map((r) => (r === keep ? merged : r)));
  };

  const tick = async (ids: string[], selected: boolean) => {
    if (analysis?.status !== 'done' || ids.length === 0) return;
    const prev = analysis;
    // Optimistic: the UI flips at once, and rolls back if the save fails.
    setAnalysis({
      ...analysis,
      ranges: analysis.ranges.map((r) => (ids.includes(r.id) ? { ...r, selected } : r)),
    });
    try {
      setAnalysis(await api.editRanges(projectId, ids.map((id) => ({ id, selected }))));
    } catch (e: any) {
      setAnalysis(prev);
      setError(e.message);
    }
  };

  // What would really be sent for dubbing: the ticked ranges, with long silences cut out
  // when that is on. The server works it out; until it answers, whole ranges are shown.
  const [skipSilence, setSkipSilence] = useState(() => localStorage.getItem('skipSilence') !== 'no');
  const [plan, setPlan] = useState<{ key: string; data: DubPlan } | null>(null);
  const planKey =
    analysis?.status === 'done'
      ? `${skipSilence}|${analysis.ranges.map((r) => `${r.start}-${r.end}-${r.lang}-${r.selected}`).join(',')}`
      : '';
  useEffect(() => {
    if (!planKey) return;
    let live = true;
    api.dubPlan(projectId, skipSilence).then((data) => { if (live) setPlan({ key: planKey, data }); }).catch(() => {});
    return () => { live = false; };
  }, [planKey, projectId, skipSilence]);
  const planned = plan && plan.key === planKey ? plan.data : null;
  const secsOf = (r: LangRange) => planned?.ranges.find((p) => p.start === r.start && p.end === r.end)?.seconds ?? r.end - r.start;
  const cost = (seconds: number) => {
    const minutes = (seconds / 60) * Math.max(1, targetCount);
    return `~${Math.round(minutes * costPerMin.credits).toLocaleString()} credits · $${(minutes * costPerMin.usd).toFixed(2)}`;
  };

  const selection: Selection | null =
    analysis?.status === 'done'
      ? {
          seconds: planned
            ? planned.seconds
            : analysis.ranges.filter((r) => r.selected).reduce((n, r) => n + (r.end - r.start), 0),
          skipSilence,
          count: analysis.ranges.filter((r) => r.selected).length,
          total: analysis.ranges.length,
          all: analysis.ranges.every((r) => r.selected),
        }
      : null;
  const selKey = selection ? `${selection.seconds.toFixed(3)}|${selection.count}|${selection.total}|${selection.skipSilence}` : '';
  const reportRef = useRef(onSelection);
  reportRef.current = onSelection;
  useEffect(() => {
    reportRef.current?.(selection);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selKey]);

  // Playback jumps over unticked ranges, so only the ticked parts are heard.
  const [playTicked, setPlayTicked] = useState(() => localStorage.getItem('playTicked') !== 'no');
  const skip =
    playTicked && analysis?.status === 'done' && selection && !selection.all
      ? analysis.ranges.filter((r) => !r.selected).map((r) => ({ start: r.start, end: r.end }))
      : [];
  const skipKey = JSON.stringify(skip);
  const skipRef = useRef(onSkipRanges);
  skipRef.current = onSkipRanges;
  useEffect(() => {
    skipRef.current?.(skip);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skipKey]);
  useEffect(() => () => skipRef.current?.([]), []);

  // Keep the playing line in view without scrolling the whole page.
  const activeId =
    analysis?.status === 'done'
      ? analysis.segments.find((s) => currentTime >= s.start_s && currentTime < s.end_s)?.id
      : undefined;
  useEffect(() => {
    const list = listRef.current;
    const el = activeRef.current;
    if (!list || !el) return;
    const top = el.offsetTop - list.offsetTop;
    if (top < list.scrollTop || top + el.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTo({ top: top - list.clientHeight / 3, behavior: 'smooth' });
    }
  }, [activeId]);

  const running = analysis?.status === 'running';
  const done = analysis?.status === 'done' ? analysis : null;
  const duration = done?.duration || videoDuration || 0;

  const langs = done ? Array.from(new Set(done.ranges.map((r) => r.lang))) : [];
  const colorOf = (lang: string) =>
    lang === 'und' ? UNKNOWN_COLOR : PALETTE[langs.indexOf(lang) % PALETTE.length];
  const secondsOf = (lang: string) =>
    done!.ranges.filter((r) => r.lang === lang).reduce((n, r) => n + (r.end - r.start), 0);
  const label = (lang: string) => (lang === 'und' ? 'Unknown' : langName(lang));

  // Click or drag on the bar to scrub; the mouse wheel over it steps through time.
  const barRef = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const [hover, setHover] = useState<number | null>(null); // seconds under the pointer

  const timeAt = (clientX: number) => {
    const box = barRef.current!.getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientX - box.left) / box.width)) * duration;
  };

  // While a boundary is being dragged the bar shows where it would land.
  const shownRanges =
    done && dragB ? withBoundary(done.ranges, dragB.i, dragB.at) ?? done.ranges : done?.ranges ?? [];

  const latest = useRef({ currentTime, duration, onSeek });
  latest.current = { currentTime, duration, onSeek };
  const hasBar = !!done && duration > 0;
  useEffect(() => {
    const el = barRef.current;
    if (!el) return;
    // Native listener: React's onWheel is passive and cannot stop the page scrolling.
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const { currentTime: now, duration: total, onSeek: seek } = latest.current;
      const step = Math.sign(e.deltaY || e.deltaX) * (e.shiftKey ? 1 : 2);
      seek(Math.max(0, Math.min(total, now + step)));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [hasBar]);

  const transcribeButton = (
    <button type="button" className="go" onClick={start} disabled={running}
      style={{ padding: '7px 14px' }}>
      {running ? 'Transcribing…' : done ? 'Transcribe again' : 'Transcribe'}
    </button>
  );

  return (
    <div className="stage">
      <div className="stage-main">
        {player}

        {done && duration > 0 && (
          <div className="timeline">
            {/* One block per language range, spanning the video's length. */}
            <div
              ref={barRef}
              onPointerDown={(e) => {
                dragging.current = true;
                e.currentTarget.setPointerCapture(e.pointerId);
                onSeek(timeAt(e.clientX));
              }}
              onPointerMove={(e) => {
                setHover(timeAt(e.clientX));
                if (dragging.current) onSeek(timeAt(e.clientX));
              }}
              onPointerUp={() => { dragging.current = false; }}
              onPointerCancel={() => { dragging.current = false; }}
              onPointerLeave={() => setHover(null)}
              role="slider"
              aria-label="Language timeline"
              aria-valuemin={0}
              aria-valuemax={Math.round(duration)}
              aria-valuenow={Math.round(currentTime)}
              className="timeline-bar"
            >
              {shownRanges.map((r) => (
                <div
                  key={r.id}
                  title={`${label(r.lang)} · ${clock(r.start)}–${clock(r.end)}`}
                  className="timeline-block"
                  style={{
                    left: `${(r.start / duration) * 100}%`,
                    width: `${((r.end - r.start) / duration) * 100}%`,
                    background: colorOf(r.lang),
                    opacity: r.selected ? 0.85 : 0.18,
                  }}
                />
              ))}
              {shownRanges.slice(0, -1).map((r, i) => (
                <div
                  key={`b${r.id}`}
                  className="timeline-boundary"
                  title="Drag to move where this language changes"
                  style={{ left: `${(r.end / duration) * 100}%` }}
                  onPointerDown={boundaryDown(i)}
                />
              ))}
              <div className="timeline-head" style={{ left: `${Math.min(100, (currentTime / duration) * 100)}%` }} />
              {hover !== null && (
                <div className="timeline-hover" style={{ left: `${(hover / duration) * 100}%` }}>
                  <span>{clock(hover)}</span>
                </div>
              )}
            </div>

            <div className="dub-pick">
              <span className="row-label" style={{ margin: 0 }}>Dub</span>
              {langs.map((l) => {
                const ids = done.ranges.filter((r) => r.lang === l).map((r) => r.id);
                const on = done.ranges.filter((r) => r.lang === l).every((r) => r.selected);
                return (
                  <label key={l} className="check">
                    <input type="checkbox" checked={on} onChange={(e) => tick(ids, e.target.checked)} />
                    <span>
                      <i className="dot" style={{ background: colorOf(l) }} />
                      {label(l)} <em>{clock(secondsOf(l))} · {cost(done.ranges.filter((r) => r.lang === l).reduce((n, r) => n + secsOf(r), 0))}</em>
                    </span>
                  </label>
                );
              })}
              <label className="check" title="Leave out pauses longer than 1.5 seconds inside the ticked parts, so you are not billed for silence">
                <input type="checkbox" checked={skipSilence} onChange={(e) => {
                  setSkipSilence(e.target.checked);
                  localStorage.setItem('skipSilence', e.target.checked ? 'yes' : 'no');
                }} />
                <span>
                  Skip long silences
                  {skipSilence && planned && planned.seconds_with_silence > planned.seconds + 0.5 &&
                    ` (saves ${clock(planned.seconds_with_silence - planned.seconds)})`}
                </span>
              </label>
              {selection && !selection.all && (
                <label className="check" title="Skip the unticked parts while playing">
                  <input type="checkbox" checked={playTicked} onChange={(e) => {
                    setPlayTicked(e.target.checked);
                    localStorage.setItem('playTicked', e.target.checked ? 'yes' : 'no');
                  }} />
                  <span>Play only ticked</span>
                </label>
              )}
              {selection && (
                <span className="readout dub-summary">
                  {selection.count === 0
                    ? 'Nothing ticked — tick a language to dub'
                    : selection.all && !(skipSilence && planned && planned.seconds_with_silence > planned.seconds + 0.5)
                      ? 'Dubbing the whole video'
                      : `Dubbing ${clock(selection.seconds)} of ${clock(duration)} — only this is sent to ElevenLabs · ${cost(selection.seconds)}`}
                </span>
              )}
            </div>

            <div className="timeline-tools">
              <button type="button" className="again" onClick={undo} disabled={undoStack.length === 0}
                title="Undo the last timeline edit (Ctrl+Z)">Undo</button>
              <button type="button" className="again" onClick={redo} disabled={redoStack.length === 0}
                title="Redo (Ctrl+Shift+Z)">Redo</button>
              <span className="readout">
                {undoStack.length > 0 ? `${undoStack.length} edit${undoStack.length === 1 ? '' : 's'} can be undone` : 'Edits to the timeline can be undone'}
              </span>
            </div>

            <div className="timeline-legend">
              {done.ranges.map((r, i) => (
                <span key={r.id} className="readout timeline-range">
                  <input
                    type="checkbox"
                    checked={r.selected}
                    onChange={(e) => tick([r.id], e.target.checked)}
                    aria-label={`Dub ${clock(r.start)}–${clock(r.end)}`}
                  />
                  <i style={{ background: colorOf(r.lang) }} />
                  <button type="button" title="Play from here" onClick={() => onSeek(r.start)}>▶</button>
                  <input
                    key={`${r.id}-${r.start}`}
                    className="timeinput"
                    defaultValue={clock(r.start)}
                    disabled={i === 0}
                    title={i === 0 ? 'The first part starts at the beginning' : 'Start time (m:ss) — edit to move the boundary'}
                    aria-label={`Start of part ${i + 1}`}
                    onBlur={(e) => { if (e.target.value.trim() !== clock(r.start)) setStart(i, e.target.value); }}
                    onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                  />
                  <span>–&nbsp;{clock(r.end)}</span>
                  <select
                    value={r.lang}
                    onChange={(e) => relabel(r, e.target.value)}
                    aria-label={`Language of ${clock(r.start)}–${clock(r.end)}`}
                  >
                    {!langOptions.some((l) => l.code === r.lang) && (
                      <option value={r.lang}>{label(r.lang)}</option>
                    )}
                    {langOptions.map((l) => (
                      <option key={l.code} value={l.code}>{l.name}</option>
                    ))}
                  </select>
                  <em className="costtag" title={`For ${Math.max(1, targetCount)} target language${targetCount === 1 ? '' : 's'}`}>
                    {cost(secsOf(r))}
                  </em>
                  <button type="button" title="Split this part at the video's current time" onClick={() => splitAt(i)}>
                    Split
                  </button>
                  {done.ranges.length > 1 && (
                    <button type="button" title="Merge this part into its neighbour" onClick={() => mergeInto(i)}>
                      Merge
                    </button>
                  )}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      <aside className="stage-side">
        <div className="stage-side-inner">
          <div className="stage-side-head">
            <p className="row-label" style={{ margin: 0 }}>Transcript</p>
            {done && langs.length > 0 && (
              <span className="readout">
                {langs.map((l) => `${label(l)} ${clock(secondsOf(l))}`).join(' · ')}
              </span>
            )}
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 8 }}>
              {running && (
                <button type="button" className="again" onClick={cancel} disabled={cancelling}>
                  {cancelling ? 'Cancelling…' : 'Cancel'}
                </button>
              )}
              {transcribeButton}
            </span>
          </div>

          <div className="spoken">
            <span className="readout">Spoken in this video:</span>
            {spokenLangs.length === 0 && <span className="readout">any language (auto)</span>}
            {spokenLangs.map((c) => (
              <button key={c} type="button" className="lang-chip" aria-pressed="true" disabled={running}
                title="Remove" onClick={() => onSpokenChange(spokenLangs.filter((x) => x !== c))}>
                {langName(c)} ×
              </button>
            ))}
            <AddLanguage
              options={langOptions.filter((l) => !spokenLangs.includes(l.code))}
              disabled={running}
              onPick={(c) => onSpokenChange([...spokenLangs, c])}
            />
            {spokenLangs.length === 1 && (
              <span className="readout">Only one: every part will be labelled {langName(spokenLangs[0])}.</span>
            )}
          </div>

          <div className="radios" role="radiogroup" aria-label="Transcription engine">
            {([
              ['whisper', 'Whisper', 'free, on this computer'],
              ['elevenlabs', 'ElevenLabs Scribe', 'uses credits, more accurate'],
            ] as const).map(([v, name, note]) => (
              <label key={v} className="radio" data-on={engine === v}>
                <input type="radio" name="transcribe-engine" checked={engine === v} disabled={running}
                  onChange={() => chooseEngine(v)} />
                <span>{name}</span><em>{note}</em>
              </label>
            ))}
          </div>
          {engine === 'whisper' ? (
            <label className="modelpick">
              <span className="readout">Model size</span>
              <select value={whisperModel} disabled={running} onChange={(e) => chooseModel(e.target.value)}>
                <option value="tiny">tiny · about 1 GB RAM · fastest, least accurate</option>
                <option value="base">base · about 1 GB RAM</option>
                <option value="small">small · about 2 GB RAM</option>
                <option value="medium">medium · about 5 GB RAM · slow, better</option>
              </select>
              {['small', 'medium'].includes(whisperModel) && (
                <span className="readout">The first run downloads the model.</span>
              )}
            </label>
          ) : (
            <p className="readout">
              Sent to ElevenLabs and billed per hour of audio (the whole video, silence included).
              Needs Speech-to-Text on your API key.
            </p>
          )}

          <label className="modelpick">
            <span className="readout">Short language changes</span>
            <select value={minRun} disabled={running} onChange={(e) => chooseMinRun(Number(e.target.value))}>
              <option value={0}>Keep every change</option>
              <option value={3}>Ignore under 3 sec</option>
              <option value={5}>Ignore under 5 sec</option>
              <option value={8}>Ignore under 8 sec</option>
              <option value={12}>Ignore under 12 sec</option>
            </select>
            <span className="readout">e.g. a few Arabic words inside Malayalam stay Malayalam.</span>
          </label>

          <p className="cost" data-free={engine === 'whisper'}>
            {engine === 'whisper'
              ? 'Estimated cost: free (runs on this computer)'
              : duration > 0
                ? `Estimated cost: about ${money((duration / 3600) * SCRIBE_USD_PER_HOUR)} · ${clock(duration)} of audio at about $${SCRIBE_USD_PER_HOUR.toFixed(2)}/hour`
                : 'Estimated cost: about $0.40 per hour of audio'}
          </p>

          <div className="radios" role="radiogroup" aria-label="What to produce">
            {([
              [false, 'Language timeline only', 'fast, no text'],
              [true, 'Timeline + transcript text', 'slower'],
            ] as const).map(([v, name, note]) => (
              <label key={name} className="radio" data-on={withText === v}>
                <input type="radio" name="transcribe-text" checked={withText === v} disabled={running}
                  onChange={() => chooseText(v)} />
                <span>{name}</span><em>{note}</em>
              </label>
            ))}
          </div>

          {done?.engine && (
            <p className="readout">
              Made with {done.engine === 'elevenlabs' ? 'ElevenLabs Scribe' : `Whisper ${done.model ?? ''}`}
            </p>
          )}

          {error && <p className="readout bad">{error}</p>}
          {analysis?.status === 'failed' && <p className="readout bad">{analysis.error}</p>}
          {running && (
            <div className="transcribe-progress">
              {progress && progress.total > 0 && (
                <>
                  <div className="bar"><div style={{ width: `${(progress.done / progress.total) * 100}%` }} /></div>
                  <span className="readout">
                    {Math.round((progress.done / progress.total) * 100)}% ·{' '}
                    {left === null ? 'estimating time left…'
                      : left < 5 ? 'almost done'
                      : `about ${left >= 60 ? `${Math.ceil(left / 60)} min` : `${left} sec`} left`}
                  </span>
                </>
              )}
              <p className="readout">
                {analysis?.status === 'running' && analysis.engine === 'elevenlabs'
                  ? 'Waiting for ElevenLabs to transcribe the audio — usually under a few minutes.'
                  : 'Transcribing on this computer — free, but a long video can take a few minutes. The first run also downloads the speech model.'}
              </p>
            </div>
          )}
          {(!analysis || analysis.status === 'none') && !error && (
            <p className="readout">
              Transcribe the audio to see which language is spoken when. This does not use ElevenLabs credits.
            </p>
          )}

          {done && done.with_text === false && (
            <div ref={listRef} className="stage-lines">
              <p className="readout">
                Language timeline only — no text was transcribed. Choose “Timeline + transcript text” and
                run it again to get the words.
              </p>
              {done.ranges.map((r) => {
                const active = currentTime >= r.start && currentTime < r.end;
                return (
                  <div key={r.id} onClick={() => onSeek(r.start)} className="line" data-active={active}
                    style={{ borderLeftColor: colorOf(r.lang) }}>
                    <span className="readout">{clock(r.start)} – {clock(r.end)}</span>
                    <span>{label(r.lang)}</span>
                  </div>
                );
              })}
              {done.ranges.length === 0 && <p className="readout">No speech was found in this video.</p>}
            </div>
          )}

          {done && done.with_text !== false && done.segments.some((s) => isLow(s.confidence)) && (
            <p className="readout">
              {done.segments.filter((s) => isLow(s.confidence)).length} of {done.segments.length} lines are greyed
              out: the engine was not sure of them, so the text may be wrong.
            </p>
          )}

          {done && done.with_text !== false && (
            <div ref={listRef} className="stage-lines">
              {done.segments.map((s) => {
                const active = s.id === activeId;
                return (
                  <div
                    key={s.id}
                    ref={active ? activeRef : undefined}
                    onClick={() => onSeek(s.start_s)}
                    className="line"
                    data-active={active}
                    data-low={isLow(s.confidence)}
                    title={isLow(s.confidence) ? 'Low confidence — this text may be wrong' : undefined}
                    style={{ borderLeftColor: colorOf(s.lang ?? 'und') }}
                  >
                    <span className="readout">
                      {clock(s.start_s)} · {label(s.lang ?? 'und')}
                      {isLow(s.confidence) && ' · unsure'}
                    </span>
                    <span dir="auto">{s.source_text}</span>
                  </div>
                );
              })}
              {done.segments.length === 0 && <p className="readout">No speech was found in this video.</p>}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
