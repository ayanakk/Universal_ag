import React, { useState, useRef, useCallback, useEffect } from 'react';


type TranscriptSegment = {
  id: string;
  speaker_id?: string;
  start_s: number;
  end_s: number;
  source_text?: string;
  translation?: string;
};

type LanguageStatus = {
  lang: string;
  status: 'pending' | 'dubbing' | 'downloading' | 'merging' | 'completed' | 'failed';
  progress: number;
  has_output: boolean;
  has_subtitles: boolean;
  error?: string | null;
};

type JobStatus =
  | 'idle'
  | 'uploading'
  | 'downloading_url'
  | 'trimming'
  | 'awaiting_approval'
  | 'submitting'
  | 'transcribing'
  | 'dubbing'
  | 'downloading'
  | 'merging'
  | 'cancelled'
  | 'completed'
  | 'failed';

const STATUS_LABELS: Record<string, string> = {
  idle: 'Ready',
  uploading: 'Uploading your video',
  downloading_url: 'Fetching the video',
  trimming: 'Trimming to your range',
  awaiting_approval: 'Awaiting your approval',
  submitting: 'Sending the audio to dub',
  transcribing: 'Transcribing the source audio',
  dubbing: "Dubbing into each speaker's voice",
  downloading: 'Collecting the dubbed audio',
  merging: 'Laying the dub back on the video',
  cancelled: 'Workflow Cancelled',
  completed: 'Dub ready',
  failed: 'Dub failed',
};

function formatClock(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

/**
 * The signal strip's bar heights. Fixed and deterministic — a stylised level
 * pattern that identifies the two lanes, not a reading of anyone's audio.
 */
const BAR_COUNT = 88;
const BAR_HEIGHTS = Array.from({ length: BAR_COUNT }, (_, i) => {
  const noise = Math.sin(i * 12.9898) * 43758.5453;
  const jitter = noise - Math.floor(noise);
  const envelope = 0.4 + 0.6 * Math.abs(Math.sin(i / 9 + 0.6));
  return Number((0.16 + 0.84 * jitter * envelope).toFixed(3));
});

/**
 * Every language ElevenLabs dubbing_v2 transcribes and dubs, transcribed from
 * their published support list. Source and target draw from the same set.
 */
const LANGUAGES = [
  { code: 'af', name: 'Afrikaans' },
  { code: 'ak', name: 'Akan' },
  { code: 'sq', name: 'Albanian' },
  { code: 'am', name: 'Amharic' },
  { code: 'ar', name: 'Arabic' },
  { code: 'hy', name: 'Armenian' },
  { code: 'as', name: 'Assamese' },
  { code: 'az', name: 'Azerbaijani' },
  { code: 'eu', name: 'Basque' },
  { code: 'be', name: 'Belarusian' },
  { code: 'bs', name: 'Bosnian' },
  { code: 'bg', name: 'Bulgarian' },
  { code: 'my', name: 'Burmese' },
  { code: 'yue', name: 'Cantonese' },
  { code: 'ca', name: 'Catalan' },
  { code: 'ceb', name: 'Cebuano' },
  { code: 'zh', name: 'Chinese' },
  { code: 'hr', name: 'Croatian' },
  { code: 'cs', name: 'Czech' },
  { code: 'da', name: 'Danish' },
  { code: 'dgo', name: 'Dogri' },
  { code: 'nl', name: 'Dutch' },
  { code: 'en', name: 'English' },
  { code: 'et', name: 'Estonian' },
  { code: 'fil', name: 'Filipino' },
  { code: 'fi', name: 'Finnish' },
  { code: 'fr', name: 'French' },
  { code: 'gl', name: 'Galician' },
  { code: 'ka', name: 'Georgian' },
  { code: 'de', name: 'German' },
  { code: 'el', name: 'Greek' },
  { code: 'gu', name: 'Gujarati' },
  { code: 'ha', name: 'Hausa' },
  { code: 'he', name: 'Hebrew' },
  { code: 'hi', name: 'Hindi' },
  { code: 'hu', name: 'Hungarian' },
  { code: 'is', name: 'Icelandic' },
  { code: 'id', name: 'Indonesian' },
  { code: 'it', name: 'Italian' },
  { code: 'ja', name: 'Japanese' },
  { code: 'jv', name: 'Javanese' },
  { code: 'kn', name: 'Kannada' },
  { code: 'kk', name: 'Kazakh' },
  { code: 'ki', name: 'Kikuyu' },
  { code: 'rw', name: 'Kinyarwanda' },
  { code: 'rn', name: 'Kirundi' },
  { code: 'ko', name: 'Korean' },
  { code: 'ky', name: 'Kyrgyz' },
  { code: 'lv', name: 'Latvian' },
  { code: 'lt', name: 'Lithuanian' },
  { code: 'lg', name: 'Luganda' },
  { code: 'mk', name: 'Macedonian' },
  { code: 'ms', name: 'Malay' },
  { code: 'ml', name: 'Malayalam' },
  { code: 'cmn', name: 'Mandarin Chinese' },
  { code: 'mr', name: 'Marathi' },
  { code: 'mn', name: 'Mongolian' },
  { code: 'ne', name: 'Nepali' },
  { code: 'no', name: 'Norwegian' },
  { code: 'fa', name: 'Persian' },
  { code: 'pl', name: 'Polish' },
  { code: 'pt', name: 'Portuguese' },
  { code: 'pa', name: 'Punjabi' },
  { code: 'ro', name: 'Romanian' },
  { code: 'ru', name: 'Russian' },
  { code: 'nso', name: 'Sepedi' },
  { code: 'st', name: 'Sesotho' },
  { code: 'sd', name: 'Sindhi' },
  { code: 'sk', name: 'Slovak' },
  { code: 'sl', name: 'Slovenian' },
  { code: 'es', name: 'Spanish' },
  { code: 'su', name: 'Sundanese' },
  { code: 'sw', name: 'Swahili' },
  { code: 'ss', name: 'Swati' },
  { code: 'sv', name: 'Swedish' },
  { code: 'tg', name: 'Tajik' },
  { code: 'ta', name: 'Tamil' },
  { code: 'te', name: 'Telugu' },
  { code: 'th', name: 'Thai' },
  { code: 'bo', name: 'Tibetan' },
  { code: 'ts', name: 'Tsonga' },
  { code: 'tn', name: 'Tswana' },
  { code: 'tr', name: 'Turkish' },
  { code: 'uk', name: 'Ukrainian' },
  { code: 'ur', name: 'Urdu' },
  { code: 'ug', name: 'Uyghur' },
  { code: 'uz', name: 'Uzbek' },
  { code: 've', name: 'Venda' },
  { code: 'vi', name: 'Vietnamese' },
  { code: 'war', name: 'Waray' },
  { code: 'cy', name: 'Welsh' },
  { code: 'wo', name: 'Wolof' },
  { code: 'yo', name: 'Yoruba' },
  { code: 'zu', name: 'Zulu' },
];

/** Shown first in the target picker before anyone searches. */
const COMMON_TARGETS = [
  'en', 'es', 'hi', 'ar', 'fr', 'pt', 'de', 'ja', 'zh', 'ru', 'ko', 'it',
  'id', 'ta', 'ml', 'te',
];

/** Matches MAX_TARGET_LANGS in routes.py — every language is billed separately. */
const MAX_TARGETS = 8;

/** Rough ElevenLabs dubbing rate, per minute, per language. */
const CREDITS_PER_MIN_PER_LANG = 3000;

const LANG_NAMES: Record<string, string> = Object.fromEntries(
  LANGUAGES.map((l) => [l.code, l.name])
);

const nameOf = (code: string) => LANG_NAMES[code] ?? code;

/** The job's stages, in the order the pipeline runs them. */
const STAGES: { label: string; match: JobStatus[]; rangeOnly?: boolean }[] = [
  { label: 'Fetch the video', match: ['uploading', 'downloading_url'] },
  { label: 'Trim to range', match: ['trimming'], rangeOnly: true },
  { label: 'Awaiting approval', match: ['awaiting_approval'] },
  { label: 'Transcribe audio', match: ['submitting', 'transcribing'] },
  { label: 'Dub to target language', match: ['dubbing'] },
  { label: 'Mix onto the video', match: ['downloading', 'merging'] },
];

function Bars() {
  return (
    <>
      {BAR_HEIGHTS.map((h, i) => (
        <i
          key={i}
          className="bar"
          style={{ '--h': h, '--i': i } as React.CSSProperties}
        />
      ))}
    </>
  );
}

type SourceMode = 'file' | 'url';

export default function App() {
  const [sourceMode, setSourceMode] = useState<SourceMode>('file');
  const [sourceLang, setSourceLang] = useState('ml');
  const [targetLangs, setTargetLangs] = useState<string[]>([]);
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [videoPreview, setVideoPreview] = useState<string | null>(null);
  const [videoUrl, setVideoUrl] = useState('');
  const [duration, setDuration] = useState<number | null>(null);
  const [useSection, setUseSection] = useState(false);
  const [startTime, setStartTime] = useState('0');
  const [endTime, setEndTime] = useState('');
  const [status, setStatus] = useState<JobStatus>('idle');
  const [progress, setProgress] = useState(0);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [segments, setSegments] = useState<TranscriptSegment[]>([]);
  const [languages, setLanguages] = useState<LanguageStatus[]>([]);
  const [targetQuery, setTargetQuery] = useState('');
  const [wantSubtitles, setWantSubtitles] = useState(true);
  const [outputType, setOutputType] = useState<'video' | 'audio'>('video');

  // Credit approval state — populated when the pipeline pauses at AWAITING_APPROVAL
  const [approval, setApproval] = useState<{
    estimated_credits: number;
    credits_remaining: number;
  } | null>(null);

  const toggleTarget = (code: string) => {
    setTargetLangs((prev) =>
      prev.includes(code)
        ? prev.filter((c) => c !== code)
        : prev.length >= MAX_TARGETS
          ? prev
          : [...prev, code]
    );
    setTargetQuery('');
  };


  const videoInputRef = useRef<HTMLInputElement>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => {
    if (pollRef.current) clearInterval(pollRef.current);
  }, []);

  const handleVideoSelect = useCallback((file: File) => {
    setVideoFile(file);
    setVideoPreview(URL.createObjectURL(file));
    setStatus('idle');
    setError(null);
    setJobId(null);
    setProgress(0);
    setDuration(null);
    setUseSection(false);
    setStartTime('0');
    setEndTime('');
  }, []);

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      setDragOver(false);
      const file = e.dataTransfer.files[0];
      if (file && file.type.startsWith('video/')) {
        handleVideoSelect(file);
      }
    },
    [handleVideoSelect]
  );

  const handleVideoChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) handleVideoSelect(file);
  };

  const pollStatus = useCallback((id: string) => {
    if (pollRef.current) clearInterval(pollRef.current);

    pollRef.current = setInterval(async () => {
      try {
        const res = await fetch(`/api/status/${id}`);
        const data = await res.json();

        setStatus(data.status);
        setProgress(data.progress);
        setLanguages(data.languages || []);

        // Show approval modal when pipeline is paused for credit confirmation
        if (data.status === 'awaiting_approval') {
          setApproval({
            estimated_credits: data.estimated_credits ?? 0,
            credits_remaining: data.credits_remaining ?? 0,
          });
          // Keep polling so cancel still works — don't stop interval here
          return;
        } else {
          setApproval(null);
        }

        if (
          data.status === 'completed' ||
          data.status === 'failed' ||
          data.status === 'cancelled'
        ) {
          if (pollRef.current) clearInterval(pollRef.current);
          if (data.status === 'completed') {
            handleFetchTranscript(id);
          }
          if (data.status === 'failed') {
            setError(data.error || 'Unknown error occurred');
          }
        }
      } catch {
        // ignore poll errors
      }
    }, 1500);
  }, []);

  const handleConvert = async () => {
    if (sourceMode === 'file' && !videoFile) return;
    if (sourceMode === 'url' && !videoUrl.trim()) return;
    if (targetLangs.length === 0) return;

    setStatus(sourceMode === 'url' ? 'downloading_url' : 'uploading');
    setProgress(0);
    setError(null);
    setLanguages(targetLangs.map((lang) => ({
      lang,
      status: 'pending' as const,
      progress: 0,
      has_output: false,
      has_subtitles: false,
    })));

    try {
      let res: Response;

      if (sourceMode === 'file') {
        // File upload — multipart form
        const formData = new FormData();
        formData.append('video', videoFile!);
        formData.append('sourceLang', sourceLang);
        formData.append('targetLangs', targetLangs.join(','));
        formData.append('subtitles', String(wantSubtitles));
        formData.append('outputType', outputType);
        if (useSection) {
          formData.append('startTime', String(sectionStart));
          if (sectionEnd !== null) formData.append('endTime', String(sectionEnd));
        }

        res = await fetch('/api/convert', {
          method: 'POST',
          body: formData,
        });
      } else {
        // URL mode — JSON body
        const body: Record<string, unknown> = {
          url: videoUrl.trim(),
          source_lang: sourceLang,
          target_langs: targetLangs,
          subtitles: wantSubtitles,
          output_type: outputType,
        };
        if (useSection) {
          body.start_time = sectionStart;
          if (sectionEnd !== null) body.end_time = sectionEnd;
        }

        res = await fetch('/api/convert-url', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
      }

      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.error || 'Upload failed');
      }

      const data = await res.json();
      setJobId(data.job_id);
      pollStatus(data.job_id);
    } catch (err: any) {
      setStatus('failed');
      setError(err.message || 'Failed to start conversion');
    }
  };

  /** Every language plus its subtitles, in one zip. */
  const handleDownloadAll = () => {
    if (jobId) window.open(`/api/download-all/${jobId}`, '_blank');
  };

  const handleDownloadOne = (lang: string) => {
    if (jobId) window.open(`/api/download/${jobId}?lang=${lang}`, '_blank');
  };

  const handleDownloadSubs = (lang: string, format: 'srt' | 'vtt') => {
    if (jobId) {
      window.open(`/api/subtitles/${jobId}?lang=${lang}&format=${format}`, '_blank');
    }
  };

  const handleDownloadSourceSubs = () => {
    if (jobId && languages.length > 0) {
      window.open(
        `/api/subtitles/${jobId}?lang=${languages[0].lang}&format=srt&track=source`,
        '_blank'
      );
    }
  };

  const handleReset = () => {
    if (pollRef.current) clearInterval(pollRef.current);
    setVideoFile(null);
    setVideoPreview(null);
    setVideoUrl('');
    setSourceLang('ml');
    setTargetLangs([]);
    setLanguages([]);
    setWantSubtitles(true);
    setOutputType('video');
    setStatus('idle');
    setProgress(0);
    setJobId(null);
    setError(null);
    setDuration(null);
    setUseSection(false);
    setStartTime('0');
    setEndTime('');
    setSegments([]);
    if (videoInputRef.current) videoInputRef.current.value = '';
  };

  
  const handleCancel = async () => {
    if (!jobId) {
      handleReset();
      return;
    }
    try {
      await fetch(`/api/cancel/${jobId}`, { method: 'POST' });
    } catch {
      // ignore cancel error
    }
    if (pollRef.current) clearInterval(pollRef.current);
    setStatus('cancelled');
    setError('Workflow cancelled by user');
  };

  const handleFetchTranscript = async (id: string) => {
    try {
      const res = await fetch(`/api/transcript/${id}`);
      const data = await res.json();
      setSegments(data.segments || []);
    } catch {
      // ignore transcript fetch error
    } finally {
      }
  };

  const handleModeSwitch = (mode: SourceMode) => {
    if (mode === sourceMode) return;
    handleReset();
    setSourceMode(mode);
  };

  const isProcessing = !['idle', 'completed', 'failed', 'cancelled'].includes(status);

  // Handlers for the credit approval modal
  const handleApprove = async () => {
    if (!jobId) return;
    setApproval(null);
    await fetch(`/api/approve/${jobId}`, { method: 'POST' });
  };

  const handleApprovalCancel = async () => {
    setApproval(null);
    await handleCancel();
  };
  const hasSource = sourceMode === 'file' ? !!videoFile : !!videoUrl.trim();

  // Section selection: blank end means "run to the end of the video".
  const sectionStart = Number(startTime === '' ? 0 : startTime);
  const sectionEnd = endTime === '' ? null : Number(endTime);

  let sectionError: string | null = null;
  if (useSection) {
    if (!Number.isFinite(sectionStart) || sectionStart < 0) {
      sectionError = 'Start must be 0 or more';
    } else if (sectionEnd !== null && !Number.isFinite(sectionEnd)) {
      sectionError = 'End must be a number of seconds';
    } else if (sectionEnd !== null && sectionEnd <= sectionStart) {
      sectionError = 'End must come after start';
    } else if (sourceMode === 'file' && duration !== null && sectionStart >= duration) {
      sectionError = `Start must be before the end of the video (${formatClock(duration)})`;
    } else if (sourceMode === 'file' && duration !== null && sectionEnd !== null && sectionEnd > duration) {
      sectionError = `End is past the video length (${formatClock(duration)})`;
    }
  }

  const sectionLength =
    sectionError || !useSection
      ? null
      : sourceMode === 'file'
        ? (sectionEnd ?? duration ?? 0) - sectionStart
        : sectionEnd !== null
          ? sectionEnd - sectionStart
          : null;

  // Rough spend preview. Only shown when we know the duration being dubbed —
  // a URL source with no explicit range gives us nothing to multiply.
  const billedSeconds =
    sectionLength !== null ? sectionLength : useSection ? null : duration;
  const creditEstimate =
    billedSeconds && targetLangs.length > 0
      ? Math.round(
          (billedSeconds / 60) * CREDITS_PER_MIN_PER_LANG * targetLangs.length
        )
      : null;

  // Target picker. Dubbing into the source language is a no-op, so it is not
  // offered. Selected chips are pinned ahead of the rest: with ~90 languages
  // behind a search box, a chosen language must never scroll out of sight.
  const selectableTargets = LANGUAGES.filter((l) => l.code !== sourceLang);
  const query = targetQuery.trim().toLowerCase();

  const matchesQuery = (l: { code: string; name: string }) =>
    !query ||
    l.name.toLowerCase().includes(query) ||
    l.code.toLowerCase().startsWith(query);

  const chosen = selectableTargets.filter((l) => targetLangs.includes(l.code));
  const rest = selectableTargets.filter(
    (l) =>
      !targetLangs.includes(l.code) &&
      matchesQuery(l) &&
      // Unsearched, the grid shows a common shortlist rather than every
      // language at once — the full set is a wall, not a choice.
      (query !== '' || COMMON_TARGETS.includes(l.code))
  );

  const visibleTargets = [...chosen.filter(matchesQuery), ...rest.slice(0, 30)];
  const hiddenTargetCount =
    selectableTargets.filter(matchesQuery).length - visibleTargets.length;

  const deliveredLangs = languages.filter((l) => l.has_output);
  const failedLangs = languages.filter((l) => l.status === 'failed');

  const visibleStages = STAGES.filter((s) => !s.rangeOnly || useSection);
  const stageIndex = visibleStages.findIndex((s) => s.match.includes(status));

  // ---- signal strip state -------------------------------------------------
  const railTone =
    status === 'failed' ? 'fail' : status === 'completed' ? 'done' : isProcessing ? 'run' : 'idle';

  const railText = isProcessing
    ? STATUS_LABELS[status] || status
    : status === 'completed'
      ? 'Dub ready'
      : status === 'failed'
        ? 'Dub failed'
        : hasSource
          ? 'Source loaded — ready to dub'
          : 'Awaiting source';

  const railPct = status === 'idle' && !jobId ? '––' : `${progress}%`;

  return (
    <>
    <div className="sheet" data-armed={hasSource ? 'yes' : 'no'}>
      <header className="masthead">
        <p className="eyebrow">dubbing desk</p>
        <h1 className="lede">
          <span>One upload</span>
          <span className="out">Every language</span>
          <span>Same voices</span>
        </h1>
      </header>

      <main className="desk">
        {/* LEFT PANEL - 25% */}
        <section className="media-stage">
          <div style={{ display: 'flex', gap: '24px', flexWrap: 'wrap' }}>
            <div style={{ flex: 1, minWidth: '200px' }}>
              <p className="row-label">Source Mode</p>
              <div className="modes">
                <button
                  type="button"
                  className="mode"
                  aria-pressed={sourceMode === 'file'}
                  onClick={() => handleModeSwitch('file')}
                  disabled={isProcessing}
                >
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                    <polyline points="17 8 12 3 7 8" />
                    <line x1="12" y1="3" x2="12" y2="15" />
                  </svg>
                  Upload
                </button>
                <button
                  type="button"
                  className="mode"
                  aria-pressed={sourceMode === 'url'}
                  onClick={() => handleModeSwitch('url')}
                  disabled={isProcessing}
                >
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
                    <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
                  </svg>
                  Link
                </button>
              </div>
            </div>

            {hasSource && (
              <div style={{ flex: 2, minWidth: '300px', display: 'flex', gap: '16px' }}>
                <label className="field" style={{ flex: 1 }}>
                  <span>Source Lang</span>
                  <select
                    value={sourceLang}
                    onChange={(e) => setSourceLang(e.target.value)}
                    disabled={isProcessing}
                  >
                    {LANGUAGES.map((l) => (
                      <option key={l.code} value={l.code}>{l.name}</option>
                    ))}
                  </select>
                </label>
              </div>
            )}
          </div>

          {hasSource && (
            <div className="targets">
              <div className="targets-head">
                <p className="row-label" style={{ margin: 0 }}>
                  Target languages
                </p>
                <span className="targets-count">
                  {targetLangs.length} of {MAX_TARGETS}
                  {creditEstimate !== null && ` · ~${creditEstimate.toLocaleString()} credits`}
                </span>
              </div>
              <input
                type="search"
                className="langsearch"
                placeholder={`Search ${selectableTargets.length} languages`}
                value={targetQuery}
                onChange={(e) => setTargetQuery(e.target.value)}
                disabled={isProcessing}
                aria-label="Search target languages"
              />

              <div className="chipgrid">
                {visibleTargets.map((l) => {
                  const on = targetLangs.includes(l.code);
                  return (
                    <button
                      key={l.code}
                      type="button"
                      className="lang-chip"
                      aria-pressed={on}
                      disabled={isProcessing || (!on && targetLangs.length >= MAX_TARGETS)}
                      onClick={() => toggleTarget(l.code)}
                    >
                      {l.name}
                    </button>
                  );
                })}
              </div>

              {visibleTargets.length === 0 ? (
                <p className="readout">
                  No language matches “{targetQuery}”.
                </p>
              ) : (
                hiddenTargetCount > 0 && (
                  <p className="readout">
                    {targetQuery
                      ? `${hiddenTargetCount} more match — keep typing to narrow`
                      : `${hiddenTargetCount} more languages — search to find them`}
                  </p>
                )
              )}

              {targetLangs.length === 0 && (
                <p className="readout bad">Pick at least one target language</p>
              )}
              {targetLangs.length > 1 && (
                <p className="readout">
                  One transcription, {targetLangs.length} dubs — each language is
                  billed separately.
                </p>
              )}
            </div>
          )}

          <div className="strip">
            <div className="lane-track">
              <div className="lane lane-src">
                <Bars />
              </div>
              <div className="lane lane-dub">
                <div className="lane-ghost" aria-hidden="true">
                  <Bars />
                </div>
                <div
                  className="lane-inner"
                  style={{ clipPath: `inset(0 ${100 - progress}% 0 0)` }}
                >
                  <Bars />
                </div>
              </div>
              {isProcessing && progress > 0 && (
                <div className="playhead" style={{ left: `${progress}%` }} />
              )}
            </div>
            <div className="rail" data-tone={railTone}>
              <span className="rail-state">
                <i className="pip" />
                <span>{railText}</span>
              </span>
              <span className="rail-pct">{railPct}</span>
            </div>
          </div>

          <div className="media-content">
            {sourceMode === 'file' &&
              (videoPreview ? (
                <div className="preview">
                  <video
                    src={videoPreview}
                    controls
                    onLoadedMetadata={(e) => setDuration(e.currentTarget.duration)}
                  />
                  <div className="filecard">
                    <b>{videoFile?.name}</b>
                    <span>
                      {videoFile && `${(videoFile.size / (1024 * 1024)).toFixed(1)} MB`}
                      {duration !== null && ` · ${formatClock(duration)}`}
                    </span>
                  </div>
                </div>
              ) : (
                <button
                  type="button"
                  className={`dropzone ${dragOver ? 'over' : ''}`}
                  onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
                  onDragLeave={() => setDragOver(false)}
                  onDrop={handleDrop}
                  onClick={() => videoInputRef.current?.click()}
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
              ))}

            {sourceMode === 'file' && (
              <input
                ref={videoInputRef}
                type="file"
                accept="video/*"
                onChange={handleVideoChange}
                hidden
              />
            )}


            {sourceMode === 'url' && (
              <div className="linkfield">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="10" />
                  <line x1="2" y1="12" x2="22" y2="12" />
                  <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1 4-10z" />
                </svg>
                <input
                  type="url"
                  placeholder="https://…"
                  aria-label="Video link"
                  value={videoUrl}
                  onChange={(e) => setVideoUrl(e.target.value)}
                  disabled={isProcessing}
                  autoFocus
                />
              </div>
            )}
            
            {hasSource && (
              <div style={{ opacity: 0.6, fontSize: '13px', textAlign: 'center', marginTop: '10px' }}>
                <p>Each speaker's voice is cloned from the video's own audio and carried into the dubbed track.</p>
              </div>
            )}

            {segments.length > 0 && (
              <div className="transcript-preview" style={{ marginTop: '24px', textAlign: 'left', width: '100%', display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
                <h3 style={{ fontSize: '14px', marginBottom: '12px', borderBottom: '1px solid var(--rule)', paddingBottom: '8px', color: 'var(--ink)' }}>
                  Generated Transcript Preview
                </h3>
                <div className="segments-list" style={{ flex: 1, overflowY: 'auto', paddingRight: '8px', paddingBottom: '20px' }}>
                  {segments.map((seg, idx) => (
                    <div key={seg.id || idx} className="segment-card" style={{ padding: '14px', background: 'var(--panel)', marginBottom: '10px', borderRadius: '8px', border: '1px solid var(--rule)' }}>
                      <div className="segment-meta" style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12px', color: 'var(--ink-mute)', marginBottom: '6px' }}>
                        <span>{formatClock(seg.start_s)} - {formatClock(seg.end_s)}</span>
                        {seg.speaker_id && <span>Speaker {seg.speaker_id}</span>}
                      </div>
                      {seg.source_text && (
                        <p className="segment-source" style={{ fontSize: '13.5px', opacity: 0.85, marginBottom: '6px' }}>{seg.source_text}</p>
                      )}
                      <p className="segment-translation" style={{ fontSize: '14px', margin: 0, fontWeight: 500, color: 'var(--ink)' }}>
                        {seg.translation || seg.source_text}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </section>
      <aside className="controls">
        <div className="controls-inner">
          {hasSource ? (
            <>
              <section className="control-group">
                <p className="row-label">Range</p>
                <div className="row-body">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={useSection}
                      onChange={(e) => setUseSection(e.target.checked)}
                      disabled={isProcessing}
                    />
                    <span>Dub part of video</span>
                  </label>

                  {useSection && (
                    <div className="fields" style={{ marginTop: '12px', flexDirection: 'column' }}>
                      <label className="field">
                        <span>Start · sec</span>
                        <input
                          type="number"
                          min="0"
                          step="0.1"
                          value={startTime}
                          onChange={(e) => setStartTime(e.target.value)}
                          disabled={isProcessing}
                        />
                      </label>
                      <label className="field">
                        <span>End · sec</span>
                        <input
                          type="number"
                          min="0"
                          step="0.1"
                          placeholder="end of video"
                          value={endTime}
                          onChange={(e) => setEndTime(e.target.value)}
                          disabled={isProcessing}
                        />
                      </label>
                      {sectionError ? (
                        <p className="readout bad">{sectionError}</p>
                      ) : (
                        sectionLength !== null && (
                          <p className="readout">
                            Dubbing {formatClock(sectionLength)}
                          </p>
                        )
                      )}
                    </div>
                  )}
                </div>
              </section>

              <section className="control-group">
                <p className="row-label">Output Type</p>
                <div className="row-body">
                  <div className="modes">
                    <button
                      type="button"
                      className="mode"
                      aria-pressed={outputType === 'video'}
                      onClick={() => setOutputType('video')}
                      disabled={isProcessing}
                    >
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
                        <polyline points="8 21 12 17 16 21" />
                      </svg>
                      Video
                    </button>
                    <button
                      type="button"
                      className="mode"
                      aria-pressed={outputType === 'audio'}
                      onClick={() => setOutputType('audio')}
                      disabled={isProcessing}
                    >
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M3 18v-6a9 9 0 0 1 18 0v6" />
                        <path d="M21 19a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3z" />
                        <path d="M3 19a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2v-3a2 2 0 0 0-2-2H3z" />
                      </svg>
                      Audio
                    </button>
                  </div>
                  <p className="readout" style={{ marginTop: '8px' }}>
                    {outputType === 'audio'
                      ? 'Translated audio track only (.mp3)'
                      : 'Dubbed video with translated audio (.mp4)'}
                  </p>
                </div>
              </section>

              <section className="control-group">
                <p className="row-label">Subtitles</p>
                <div className="row-body">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={wantSubtitles}
                      onChange={(e) => setWantSubtitles(e.target.checked)}
                      disabled={isProcessing}
                    />
                    <span>Include subtitle files</span>
                  </label>
                  <p className="readout" style={{ marginTop: '8px' }}>
                    {wantSubtitles
                      ? '.srt and .vtt per language, plus the original track'
                      : 'Dubbed video only — no subtitle files'}
                  </p>
                </div>
              </section>

              <section className="control-group" style={{ borderBottom: 'none' }}>
                <div className="render-actions">
                  {status === 'idle' && (
                    <button
                      type="button"
                      className="go"
                      onClick={handleConvert}
                      disabled={!!sectionError || targetLangs.length === 0}
                    >
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <polyline points="16 3 21 3 21 8" />
                        <line x1="4" y1="20" x2="21" y2="3" />
                        <polyline points="21 16 21 21 16 21" />
                        <line x1="15" y1="15" x2="21" y2="21" />
                        <line x1="4" y1="4" x2="9" y2="9" />
                      </svg>
                      {targetLangs.length === 1
                        ? `Dub to ${nameOf(targetLangs[0])}`
                        : `Dub to ${targetLangs.length} languages`}
                    </button>
                  )}

                  {isProcessing && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                      <ol className="stages">
                        {visibleStages.map((stage, i) => (
                          <li
                            key={stage.label}
                            data-state={i < stageIndex ? 'done' : i === stageIndex ? 'now' : 'next'}
                          >
                            {stage.label}
                          </li>
                        ))}
                      </ol>

                      {languages.length > 1 && (
                        <div className="langtrack">
                          <p className="row-label" style={{ marginBottom: '8px' }}>
                            Languages
                          </p>
                          {languages.map((l) => (
                            <div key={l.lang} className="langrow" data-state={l.status}>
                              <span className="langrow-name">
                                {nameOf(l.lang)}
                              </span>
                              <span className="langrow-bar">
                                <i style={{ width: `${l.progress}%` }} />
                              </span>
                              <span className="langrow-pct">
                                {l.status === 'failed' ? '—' : `${l.progress}%`}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}

                      <button
                        type="button"
                        className="again"
                        onClick={handleCancel}
                        style={{ borderColor: 'var(--alert)', color: 'var(--alert)', width: '100%', marginTop: '6px' }}
                      >
                        Stop Workflow
                      </button>
                    </div>
                  )}

                  {status === 'completed' && (
                    <div className="done">
                      <button
                        type="button"
                        className="get"
                        onClick={
                          deliveredLangs.length > 1
                            ? handleDownloadAll
                            : () => handleDownloadOne(deliveredLangs[0]?.lang)
                        }
                        style={{ width: '100%' }}
                      >
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                          <polyline points="7 10 12 15 17 10" />
                          <line x1="12" y1="15" x2="12" y2="3" />
                        </svg>
                        {deliveredLangs.length > 1
                          ? `Download all ${deliveredLangs.length} · .zip`
                          : outputType === 'audio' ? 'Download the audio' : 'Download the dub'}
                      </button>

                      {deliveredLangs.length > 1 && (
                        <p className="readout" style={{ marginTop: '8px' }}>
                          {wantSubtitles
                            ? 'Video + .srt + .vtt for each language'
                            : 'One video per language'}
                        </p>
                      )}

                      {failedLangs.length > 0 && (
                        <p className="readout bad" style={{ marginTop: '8px' }}>
                          {failedLangs.map((l) => nameOf(l.lang)).join(', ')}{' '}
                          {failedLangs.length === 1 ? 'did not' : 'did not'} finish —
                          the rest are ready.
                        </p>
                      )}

                      <div className="filelist">
                        {deliveredLangs.map((l) => (
                          <div key={l.lang} className="filerow">
                            <span className="filerow-name">{nameOf(l.lang)}</span>
                            <span className="filerow-links">
                              <button
                                type="button"
                                onClick={() => handleDownloadOne(l.lang)}
                              >
                                {outputType === 'audio' ? 'mp3' : 'mp4'}
                              </button>
                              {l.has_subtitles && (
                                <>
                                  <button type="button" onClick={() => handleDownloadSubs(l.lang, 'srt')}>
                                    srt
                                  </button>
                                  <button type="button" onClick={() => handleDownloadSubs(l.lang, 'vtt')}>
                                    vtt
                                  </button>
                                </>
                              )}
                            </span>
                          </div>
                        ))}
                        {deliveredLangs.some((l) => l.has_subtitles) && (
                          <div className="filerow">
                            <span className="filerow-name">
                              {nameOf(sourceLang)} (original)
                            </span>
                            <span className="filerow-links">
                              <button type="button" onClick={handleDownloadSourceSubs}>
                                srt
                              </button>
                            </span>
                          </div>
                        )}
                      </div>

                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%', marginTop: '10px' }}>
                        Dub another video
                      </button>
                    </div>
                  )}

                  
                  {status === 'cancelled' && (
                    <div className="failure">
                      <p>Workflow was cancelled.</p>
                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%' }}>
                        Start over
                      </button>
                    </div>
                  )}

                  {status === 'failed' && (
                    <div className="failure">
                      <p>{error || 'The dub stopped before it finished.'}</p>
                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%' }}>
                        Start over
                      </button>
                    </div>
                  )}
                </div>
              </section>
            </>
          ) : (
            <div style={{ textAlign: 'center', opacity: 0.5, fontSize: '13px' }}>
              <p>Add a video to begin</p>
            </div>
          )}
        </div>
      </aside>

        {/* RIGHT PANEL - 75% */}
        </main>

      <footer className="colophon">
        <span>ElevenLabs dubbing · transcribe, translate, clone</span>
      </footer>
      {/* Read-only Transcript Preview below video logic is moved to media-content area */}
    </div>

      {/* ── Credit Approval Modal ───────────────────────────────────────── */}
      {approval && status === 'awaiting_approval' && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999,
          background: 'rgba(0,0,0,0.72)',
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          backdropFilter: 'blur(6px)',
        }}>
          <div style={{
            background: '#16171c',
            border: '1px solid rgba(255,255,255,0.10)',
            borderRadius: '16px',
            padding: '32px 36px',
            width: '420px',
            maxWidth: '92vw',
            boxShadow: '0 24px 80px rgba(0,0,0,0.6)',
            fontFamily: 'inherit',
          }}>
            {/* Header */}
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '24px' }}>
              <span style={{ fontSize: '22px' }}>⚡</span>
              <h2 style={{ margin: 0, fontSize: '18px', fontWeight: 700, color: '#fff' }}>
                Credit Approval Required
              </h2>
            </div>

            {/* Credit rows */}
            <div style={{
              background: 'rgba(255,255,255,0.04)',
              borderRadius: '10px',
              padding: '16px 20px',
              marginBottom: '20px',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
            }}>
              {([
                ['Estimated credits needed', `~${approval.estimated_credits.toLocaleString()}`, '#f0c040'],
                ['Your current balance', approval.credits_remaining.toLocaleString(),
                  approval.credits_remaining >= approval.estimated_credits ? '#5af0a0' : '#f05a5a'],
                ['After this job', Math.max(0, approval.credits_remaining - approval.estimated_credits).toLocaleString(),
                  approval.credits_remaining >= approval.estimated_credits ? '#aaa' : '#f05a5a'],
                ['Approx. cost', `~$${((approval.estimated_credits / 100000) * 5.79).toFixed(2)}`, '#aaa'],
              ] as [string, string, string][]).map(([label, value, color]) => (
                <div key={label} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ color: '#888', fontSize: '14px' }}>{label}</span>
                  <span style={{ color, fontWeight: 600, fontSize: '14px', fontVariantNumeric: 'tabular-nums' }}>
                    {value}
                    {label === 'After this job' && (
                      <span style={{ marginLeft: '6px', fontSize: '12px' }}>
                        {approval.credits_remaining >= approval.estimated_credits ? '✅' : '⚠️ Low'}
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>

            {/* Warning if insufficient balance */}
            {approval.credits_remaining < approval.estimated_credits && (
              <p style={{
                color: '#f0a050', fontSize: '13px', marginBottom: '16px',
                background: 'rgba(240,100,50,0.10)', borderRadius: '8px',
                padding: '10px 14px', margin: '0 0 16px',
              }}>
                ⚠️ Your balance may be insufficient. The job may fail partway through.
              </p>
            )}

            {/* Buttons */}
            <div style={{ display: 'flex', gap: '12px', marginTop: '8px' }}>
              <button
                id="approval-cancel-btn"
                onClick={handleApprovalCancel}
                style={{
                  flex: 1, padding: '12px', borderRadius: '10px',
                  border: '1px solid rgba(255,255,255,0.12)',
                  background: 'transparent', color: '#aaa',
                  cursor: 'pointer', fontSize: '14px', fontWeight: 600,
                  transition: 'background 0.15s',
                }}
                onMouseEnter={e => (e.currentTarget.style.background = 'rgba(255,255,255,0.06)')}
                onMouseLeave={e => (e.currentTarget.style.background = 'transparent')}
              >
                Cancel
              </button>
              <button
                id="approval-approve-btn"
                onClick={handleApprove}
                style={{
                  flex: 2, padding: '12px', borderRadius: '10px',
                  border: 'none',
                  background: 'linear-gradient(135deg, #6c63ff, #48b0f7)',
                  color: '#fff', cursor: 'pointer', fontSize: '14px', fontWeight: 700,
                  boxShadow: '0 4px 16px rgba(108,99,255,0.35)',
                  transition: 'opacity 0.15s',
                }}
                onMouseEnter={e => (e.currentTarget.style.opacity = '0.88')}
                onMouseLeave={e => (e.currentTarget.style.opacity = '1')}
              >
                ✅ Approve &amp; Dub
              </button>
            </div>

            <p style={{ color: '#555', fontSize: '12px', textAlign: 'center', marginTop: '14px', marginBottom: 0 }}>
              Auto-cancels in 10 minutes if no response
            </p>
          </div>
        </div>
      )}
    </>
  );
}