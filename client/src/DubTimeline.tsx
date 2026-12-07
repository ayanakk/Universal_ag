import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type DubLang, type DubLine, type DubView, type Project } from './api';

type Props = {
  project: Project;
  videoRef: React.RefObject<HTMLVideoElement>;
  /** The dubbing job's status; the saved dub is reloaded when a job finishes. */
  jobStatus: string;
  busy: boolean; // a job is running
  nameOf: (code: string) => string;
  onSpeak: () => void;
  onRegenerate: (lang: string, line: string) => void;
  outputType: 'video' | 'audio';
  wantSubtitles: boolean;
  onSeek: (t: number) => void;
  refresh: number; // bumped when a translation is started
};

const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

const STATUS_TEXT: Record<DubLine['status'], string> = {
  text: 'not spoken',
  ready: 'ready',
  edited: 'text changed',
  too_long: 'too long',
  failed: 'failed',
};

/** Translate -> Dub -> Export, with every line editable. Each step is saved on the project. */
export default function DubTimeline({
  project, videoRef, jobStatus, busy, nameOf, onSpeak, onRegenerate, outputType, wantSubtitles, onSeek, refresh,
}: Props) {
  const [view, setView] = useState<DubView | null>(null);
  const [lang, setLang] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [format, setFormat] = useState<'video' | 'audio'>(outputType);
  const [subs, setSubs] = useState(wantSubtitles);
  const [preview, setPreview] = useState(false);
  const [previewSrc, setPreviewSrc] = useState('');
  const audioRef = useRef<HTMLAudioElement>(null);
  const lineAudio = useRef<HTMLAudioElement | null>(null);
  const isTts = project.dubbing_model === 'tts';

  const load = useCallback(async () => {
    try {
      const v = await api.dubGet(project.id);
      setView(v);
      setLang((cur) => (cur && v.langs[cur] ? cur : Object.keys(v.langs)[0] ?? null));
    } catch (e: any) {
      setError(e.message);
    }
  }, [project.id]);

  useEffect(() => { load(); }, [load, jobStatus, refresh]);
  useEffect(() => {
    if (view?.status !== 'translating') return;
    const t = setInterval(load, 1200);
    return () => clearInterval(t);
  }, [view?.status, load]);

  const cur: DubLang | null = lang && view ? view.langs[lang] ?? null : null;

  // ---- preview: play the dubbed audio next to the (muted) video ----
  useEffect(() => {
    const v = videoRef.current;
    const a = audioRef.current;
    if (!v || !a) return;
    if (!preview) { a.pause(); v.muted = false; return; }
    v.muted = true;
    const sync = () => { if (Math.abs(a.currentTime - v.currentTime) > 0.25) a.currentTime = v.currentTime; };
    const play = () => { sync(); a.play().catch(() => {}); };
    const pause = () => a.pause();
    const rate = () => { a.playbackRate = v.playbackRate; };
    v.addEventListener('play', play);
    v.addEventListener('pause', pause);
    v.addEventListener('seeked', sync);
    v.addEventListener('timeupdate', sync);
    v.addEventListener('ratechange', rate);
    if (!v.paused) play();
    return () => {
      v.removeEventListener('play', play);
      v.removeEventListener('pause', pause);
      v.removeEventListener('seeked', sync);
      v.removeEventListener('timeupdate', sync);
      v.removeEventListener('ratechange', rate);
      a.pause();
      v.muted = false;
    };
  }, [preview, lang, videoRef, view?.langs[lang ?? '']?.lines]);

  if (!view || Object.keys(view.langs).length === 0) {
    if (!isTts) return null;
    return (
      <section className="dubtl">
        <h2 className="dubtl-title">Dub timeline</h2>
        {view?.status === 'translating'
          ? <p className="readout">Translating the transcript…</p>
          : <p className="readout">Step 1 — press “Translate” above. The translated lines appear here to read and edit before anything is spoken.</p>}
        {(view?.error || error) && <p className="readout bad">{view?.error || error}</p>}
      </section>
    );
  }

  const speakable = cur ? cur.lines.filter((l) => l.status !== 'ready' && l.status !== 'too_long' && l.text.trim()) : [];
  const chars = speakable.reduce((n, l) => n + l.text.length, 0);
  const stepNow = !cur ? 1 : cur.stage === 'translated' ? 2 : 3;

  const edit = async (line: DubLine, text: string) => {
    if (!lang || text.trim() === line.text) return;
    try {
      const next = await api.dubEditLine(project.id, lang, line.id, text);
      setView((v) => v && ({ ...v, langs: { ...v.langs, [lang]: next } }));
    } catch (e: any) { setError(e.message); }
  };

  const playLine = (line: DubLine) => {
    if (!lang) return;
    lineAudio.current?.pause();
    const a = new Audio(`/api/projects/${project.id}/dub/${lang}/lines/${line.id}/audio?t=${Date.now()}`);
    lineAudio.current = a;
    a.play().catch(() => {});
  };

  const doExport = async () => {
    if (!lang) return;
    setExporting(true);
    setError(null);
    try {
      await api.dubExport(project.id, lang, format, subs);
      await load();
    } catch (e: any) { setError(e.message); }
    setExporting(false);
  };

  const exp = cur?.exports ?? {};
  const link = (kind: string, label: string) =>
    exp[kind] ? <a key={kind} href={`/api/projects/${project.id}/dub/${lang}/export/${kind}`}>{label}</a> : null;

  return (
    <section className="dubtl">
      <div className="dubtl-head">
        <h2 className="dubtl-title">Dub timeline</h2>
        <ol className="dubtl-steps">
          {(isTts ? ['Translate', 'Dub', 'Export'] : ['Dub', 'Export']).map((name, i) => {
            const n = isTts ? i + 1 : i + 2;
            return <li key={name} data-on={n === stepNow} data-done={n < stepNow}>{i + 1}. {name}</li>;
          })}
        </ol>
      </div>

      {Object.keys(view.langs).length > 1 && (
        <div className="dubtl-tabs">
          {Object.keys(view.langs).map((l) => (
            <button key={l} type="button" className="again" data-on={l === lang} onClick={() => setLang(l)}>{nameOf(l)}</button>
          ))}
        </div>
      )}

      {cur?.stale && (
        <p className="readout bad">
          The transcript or ticked parts changed after this was translated. Press “Translate” above to update only the lines that changed.
        </p>
      )}
      {(view.error || error) && <p className="readout bad">{view.error || error}</p>}

      {cur && (
        <>
          {cur.model === 'tts' ? (
            <div className="dubtl-lines">
              {cur.lines.map((l) => (
                <div key={l.id} className="dubline" data-status={l.status}>
                  <button type="button" className="dubline-time" onClick={() => onSeek(l.start)} title="Jump the video here">
                    {clock(l.start)}
                  </button>
                  <div className="dubline-text">
                    <p className="dubline-src">{l.source_text}</p>
                    <textarea
                      defaultValue={l.text}
                      key={`${l.id}:${l.text}`}
                      rows={Math.max(1, Math.ceil(l.text.length / 70))}
                      disabled={busy}
                      onBlur={(e) => edit(l, e.target.value)}
                    />
                  </div>
                  <div className="dubline-side">
                    <em className="chip" data-s={l.status}>{STATUS_TEXT[l.status]}</em>
                    {(l.status === 'ready' || l.status === 'edited' || l.status === 'too_long') && (
                      <button type="button" className="again" onClick={() => playLine(l)} title="Hear this line">▶</button>
                    )}
                    {(l.status === 'edited' || l.status === 'failed' || l.status === 'too_long') && (
                      <button type="button" className="again" disabled={busy}
                        onClick={() => onRegenerate(lang!, l.id)}
                        title="Speak just this line again (pays only for its characters)">Regenerate</button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="dubtl-lines">
              {cur.lines.map((l) => (
                <div key={l.id} className="dubline">
                  <button type="button" className="dubline-time" onClick={() => onSeek(l.start)}>{clock(l.start)}</button>
                  <div className="dubline-text">
                    <p className="dubline-src">{l.source_text}</p>
                    <p>{l.text}</p>
                  </div>
                </div>
              ))}
              <p className="readout">Dubbed by ElevenLabs as a whole, so lines cannot be edited one by one. Preview it, then export.</p>
            </div>
          )}

          <div className="dubtl-actions">
            {cur.model === 'tts' && speakable.length > 0 && (
              <button type="button" className="go" disabled={busy || !project.voice_consent} onClick={onSpeak}
                title={project.voice_consent ? '' : 'Tick the voice-rights box in the dubbing settings first'}>
                Dub {speakable.length} line{speakable.length === 1 ? '' : 's'} · {chars.toLocaleString()} characters · about ${(chars / 1000 * 0.08).toFixed(2)}
              </button>
            )}
            {(cur.stage === 'dubbed' || cur.has_track) && (
              <label className="check">
                <input type="checkbox" checked={preview} onChange={(e) => { setPreviewSrc(`/api/projects/${project.id}/dub/${lang}/preview.wav?t=${Date.now()}`); setPreview(e.target.checked); }} />
                <span>Preview the dub on the video above</span>
              </label>
            )}
          </div>
          {preview && lang && (
            <audio ref={audioRef} src={previewSrc} preload="auto" />
          )}

          {cur.stage === 'dubbed' && (
            <div className="dubtl-export">
              <p className="row-label">3. Export</p>
              <div className="radios" role="radiogroup" aria-label="Export format">
                {([['video', 'Video (.mp4) with the dubbed audio'], ['audio', 'Audio only (.mp3)']] as const).map(([v, name]) => (
                  <label key={v} className="radio" data-on={format === v}>
                    <input type="radio" name="export-format" checked={format === v} onChange={() => setFormat(v)} />
                    <span>{name}</span>
                  </label>
                ))}
              </div>
              <label className="check" style={{ marginTop: 8 }}>
                <input type="checkbox" checked={subs} onChange={(e) => setSubs(e.target.checked)} />
                <span>Also write subtitle files (.srt, .vtt)</span>
              </label>
              {cur.lines.some((l) => l.status === 'too_long') && (
                <p className="readout bad">Some lines are still longer than their gap and will run into the next line. Shorten their text and regenerate, or export anyway.</p>
              )}
              <button type="button" className="go" style={{ marginTop: 10 }} disabled={exporting || busy} onClick={doExport}>
                {exporting ? 'Exporting…' : `Export ${nameOf(lang!)}`}
              </button>
              {Object.keys(exp).length > 0 && (
                <p className="dubtl-links">
                  Ready: {link('video', 'video .mp4')} {link('audio', 'audio .mp3')} {link('srt', '.srt')} {link('vtt', '.vtt')}
                </p>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
