import React, { useState, useRef, useEffect, useCallback } from 'react';
import type { Project } from './api';
import { api } from './api';
import LanguageTimeline, { type Selection } from './LanguageTimeline';
import { AddVideo, TrimPanel } from './VideoPanels';
import DubTimeline from './DubTimeline';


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
  | 'translating'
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
  translating: 'Translating the transcript',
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
 * Every language ElevenLabs dubbing_v2 transcribes and dubs, transcribed from
 * their published support list. Source and target draw from the same set.
 */
export const LANGUAGES = [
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
export const COMMON_TARGETS = [
  'en', 'es', 'hi', 'ar', 'fr', 'pt', 'de', 'ja', 'zh', 'ru', 'ko', 'it',
  'id', 'ta', 'ml', 'te',
];

/** Matches MAX_TARGET_LANGS in routes.py — every language is billed separately. */
export const MAX_TARGETS = 8;

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];

/** Source choices: "auto" lets ElevenLabs detect the spoken language. */
export const SOURCE_LANGUAGES = [{ code: 'auto', name: 'Auto-detect' }, ...LANGUAGES];

/** ElevenLabs lists Dubbing v2 (the model this app uses) at 13,500 credits per minute
 *  per language. Keep in step with _CREDITS_PER_SEC_PER_LANG (225/sec) in the server. */
const CREDITS_PER_MIN_PER_LANG = 13500;

/** Dubbing v1 (older, cheaper): 2,000 credits/min with a watermark, 3,000 without; the API
 *  bills $0.33 / $0.50 per minute. v2 is $2.20. Keep in step with estimate_cost() in the server. */
const V1_CREDITS_PER_MIN = { watermark: 2000, clean: 3000 };
const USD_PER_MIN = { v2: 2.2, v1Watermark: 0.33, v1: 0.5 };

const LANG_NAMES: Record<string, string> = Object.fromEntries(
  SOURCE_LANGUAGES.map((l) => [l.code, l.name])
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

/** The Dub step of the voice clone method (translating happens before, on the timeline). */
const TTS_STAGES: typeof STAGES = [
  { label: 'Awaiting approval', match: ['awaiting_approval'] },
  { label: 'Clone the voice', match: ['submitting'] },
  { label: 'Speak the translation', match: ['dubbing'] },
];

/** Text-to-speech is billed per character. A minute of speech is roughly 900 characters
 *  (about 15 a second), so the preview before translating is only a guess; the approval
 *  box shows the real count. $0.08 per 1,000 characters ($0.04 on Flash). */
const TTS_CHARS_PER_MIN = 900;
const TTS_USD_PER_1K = { standard: 0.08, flash: 0.04 };

type Props = {
  project: Project;
  onBack: () => void;
  onProjectChange: (p: Project) => void;
};

export default function ProjectWorkspace({ project, onBack, onProjectChange }: Props) {
  const [sourceLang, setSourceLang] = useState(project.source_lang);
  const [targetLangs, setTargetLangs] = useState<string[]>(project.target_langs);
  const [videoPreview, setVideoPreview] = useState<string | null>(
    project.has_video ? `/api/projects/${project.id}/video` : null
  );
  const [videoMeta, setVideoMeta] = useState<{ name: string; size: number } | null>(
    project.has_video && project.video_filename
      ? { name: project.video_filename, size: project.video_size ?? 0 }
      : null
  );
  const [uploading, setUploading] = useState(false);
  const [duration, setDuration] = useState<number | null>(null);
  const [currentTime, setCurrentTime] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  // Unticked stretches that playback jumps over (set by the language timeline).
  const skipRef = useRef<{ start: number; end: number }[]>([]);
  const playerRef = useRef<HTMLDivElement>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [panel, setPanel] = useState<null | 'replace' | 'trim'>(null);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [muted, setMuted] = useState(false);

  // While playing, jump over unticked ranges. Checked every frame: the video's own
  // time updates arrive only about four times a second, which would let a bit of
  // the skipped part through.
  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const step = () => {
      const v = videoRef.current;
      const ranges = skipRef.current;
      if (v && ranges.length) {
        const now = v.currentTime;
        const hit = ranges.find((r) => now >= r.start && now < r.end);
        if (hit) {
          // Adjacent unticked ranges are one stretch: land after the last of them.
          let t: number = hit.end;
          for (let moved = true; moved; ) {
            const from: number = t;
            const next = ranges.find((r) => r.start <= from + 0.05 && r.end > from);
            moved = !!next;
            if (next) t = next.end;
          }
          if (Number.isFinite(v.duration) && t >= v.duration - 0.1) {
            v.pause();
            v.currentTime = v.duration;
          } else {
            v.currentTime = t;
          }
          setCurrentTime(v.currentTime);
        }
      }
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  const seekTo = (t: number) => {
    const v = videoRef.current;
    if (!v) return;
    const max = Number.isFinite(v.duration) ? v.duration : t;
    v.currentTime = Math.max(0, Math.min(max, t));
    setCurrentTime(v.currentTime);
  };
  const seekBy = (delta: number) => {
    const v = videoRef.current;
    if (v) seekTo(v.currentTime + delta);
  };
  const togglePlay = () => {
    const v = videoRef.current;
    if (!v) return;
    if (v.paused) v.play().catch(() => {});
    else v.pause();
  };
  const toggleFullscreen = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else playerRef.current?.requestFullscreen?.();
  };
  const changeRate = (r: number) => {
    setRate(r);
    if (videoRef.current) videoRef.current.playbackRate = r;
  };

  // Keyboard: Space/K play-pause, ←/→ 5 s, J/L 10 s, M mute, F fullscreen,
  // < and > change speed. Ignored while typing in a field.
  const keysRef = useRef({ seekBy, togglePlay, toggleFullscreen, changeRate, rate });
  keysRef.current = { seekBy, togglePlay, toggleFullscreen, changeRate, rate };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName))) return;
      if (e.ctrlKey || e.metaKey || e.altKey || !videoRef.current) return;
      const k = keysRef.current;
      const speeds = SPEEDS;
      const i = speeds.indexOf(k.rate);
      switch (e.key) {
        case ' ': case 'k': case 'K': k.togglePlay(); break;
        case 'ArrowLeft': k.seekBy(-5); break;
        case 'ArrowRight': k.seekBy(5); break;
        case 'j': case 'J': k.seekBy(-10); break;
        case 'l': case 'L': k.seekBy(10); break;
        case 'm': case 'M': setMuted((m) => !m); break;
        case 'f': case 'F': k.toggleFullscreen(); break;
        case '<': k.changeRate(speeds[Math.max(0, (i < 0 ? 2 : i) - 1)]); break;
        case '>': k.changeRate(speeds[Math.min(speeds.length - 1, (i < 0 ? 2 : i) + 1)]); break;
        default: return;
      }
      e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  const [useSection, setUseSection] = useState(
    project.start_time !== null || project.end_time !== null
  );
  const [startTime, setStartTime] = useState(String(project.start_time ?? 0));
  const [endTime, setEndTime] = useState(
    project.end_time === null ? '' : String(project.end_time)
  );
  const [status, setStatus] = useState<JobStatus>('idle');
  const [progress, setProgress] = useState(0);
  const [jobId, setJobId] = useState<string | null>(project.last_job_id);
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [segments, setSegments] = useState<TranscriptSegment[]>([]);
  const [languages, setLanguages] = useState<LanguageStatus[]>([]);
  const [targetQuery, setTargetQuery] = useState('');
  const [wantSubtitles, setWantSubtitles] = useState(project.subtitles);
  const [dubTick, setDubTick] = useState(0);
  const [dubModel, setDubModel] = useState<'v1' | 'v2' | 'tts'>(project.dubbing_model ?? 'v2');
  const [ttsModel, setTtsModel] = useState<'auto' | 'flash' | 'v3'>(project.tts_model ?? 'auto');
  const [voiceConsent, setVoiceConsent] = useState(project.voice_consent ?? false);
  const [v1Watermark, setV1Watermark] = useState(project.v1_watermark ?? false);
  const [outputType, setOutputType] = useState<'video' | 'audio'>(
    project.output_type === 'audio' ? 'audio' : 'video'
  );
  const [saveState, setSaveState] = useState<'saved' | 'saving' | 'error'>('saved');

  // Credit approval state — populated when the pipeline pauses at AWAITING_APPROVAL
  const [approval, setApproval] = useState<{
    estimated_usd: number | null;
    characters: number | null;
    dubbing_model: string;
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

  // Reopening a project restores its most recent dubbing job.
  useEffect(() => {
    if (!project.last_job_id) return;
    const id = project.last_job_id;
    (async () => {
      try {
        const res = await fetch(`/api/status/${id}`);
        if (!res.ok) return;
        const data = await res.json();
        setStatus(data.status);
        setProgress(data.progress);
        setLanguages(data.languages || []);
        if (data.status === 'completed') {
          handleFetchTranscript(id);
        } else if (data.status === 'failed') {
          setError(data.error || 'Unknown error occurred');
        } else if (data.status === 'cancelled') {
          setError('Workflow cancelled by user');
        } else {
          pollStatus(id);
        }
      } catch {
        // job state is best-effort on open
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** Forget the displayed job (the project and its video stay). */
  const clearJobView = () => {
    if (pollRef.current) clearInterval(pollRef.current);
    setStatus('idle');
    setError(null);
    setJobId(null);
    setProgress(0);
    setLanguages([]);
    setSegments([]);
    setApproval(null);
  };

  /** A new, replaced or trimmed video was saved: reset everything tied to the old one. */
  const onVideoChanged = (updated: Project) => {
    onProjectChange(updated);
    setVideoPreview(`/api/projects/${project.id}/video?v=${Date.now()}`);
    setVideoMeta({ name: updated.video_filename ?? 'video', size: updated.video_size ?? 0 });
    setDuration(null);
    setCurrentTime(0);
    clearJobView();
    // The server clears the "dub part of video" range along with the old timeline.
    setUseSection(false);
    setStartTime('0');
    setEndTime('');
    savedKey.current = JSON.stringify({
      source_lang: updated.source_lang,
      target_langs: updated.target_langs,
      subtitles: updated.subtitles,
      output_type: updated.output_type,
      start_time: updated.start_time,
      end_time: updated.end_time,
      dubbing_model: updated.dubbing_model,
      v1_watermark: updated.v1_watermark,
      tts_model: updated.tts_model ?? 'auto',
      voice_consent: updated.voice_consent ?? false,
    });
    setPanel(null);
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
            estimated_usd: data.estimated_usd ?? null,
            characters: data.characters ?? null,
            dubbing_model: data.dubbing_model ?? 'v2',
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

  const handleConvert = async (sampleS?: number) => {
    if (!videoPreview || targetLangs.length === 0) return;

    setStatus('uploading');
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
      await saveSettings();
      const data = await api.convert(project.id, sampleS, selection?.skipSilence);
      setJobId(data.job_id);
      pollStatus(data.job_id);
      api.getProject(project.id).then(onProjectChange).catch(() => {});
    } catch (err: any) {
      setStatus('failed');
      setError(err.message || 'Failed to start conversion');
    }
  };

  /** Step 1 of the voice clone method: translate, shown on the dub timeline (no ElevenLabs cost). */
  const handleTranslate = async () => {
    setError(null);
    try {
      await saveSettings();
      await api.dubTranslate(project.id);
      setDubTick((n) => n + 1);
    } catch (err: any) {
      setError(err.message || 'Could not start the translation');
    }
  };

  /** Dub step / one-line regenerate: a job like any other, so the same progress and approval box apply. */
  const startDubJob = async (start: () => Promise<{ job_id: string }>) => {
    setError(null);
    try {
      await saveSettings();
      const data = await start();
      setStatus('submitting');
      setProgress(0);
      setJobId(data.job_id);
      pollStatus(data.job_id);
    } catch (err: any) {
      setError(err.message || 'Could not start dubbing');
    }
  };

  const handleReset = clearJobView;
  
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
  const hasSource = !!videoPreview;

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
    } else if (duration !== null && sectionStart >= duration) {
      sectionError = `Start must be before the end of the video (${formatClock(duration)})`;
    } else if (duration !== null && sectionEnd !== null && sectionEnd > duration) {
      sectionError = `End is past the video length (${formatClock(duration)})`;
    }
  }

  const sectionLength =
    sectionError || !useSection
      ? null
      : (sectionEnd ?? duration ?? 0) - sectionStart;

  // Project details save themselves shortly after any change.
  const settings = {
    source_lang: sourceLang,
    target_langs: targetLangs,
    subtitles: wantSubtitles,
    output_type: outputType,
    start_time: useSection ? sectionStart : null,
    end_time: useSection ? sectionEnd : null,
    dubbing_model: dubModel,
    v1_watermark: v1Watermark,
    tts_model: ttsModel,
    voice_consent: voiceConsent,
  };
  const settingsKey = JSON.stringify(settings);
  const savedKey = useRef(
    JSON.stringify({
      source_lang: project.source_lang,
      target_langs: project.target_langs,
      subtitles: project.subtitles,
      output_type: project.output_type,
      start_time: project.start_time,
      end_time: project.end_time,
      dubbing_model: project.dubbing_model ?? 'v2',
      v1_watermark: project.v1_watermark ?? false,
      tts_model: project.tts_model ?? 'auto',
      voice_consent: project.voice_consent ?? false,
    })
  );

  const saveSettings = async () => {
    if (settingsKey === savedKey.current) return;
    setSaveState('saving');
    try {
      const updated = await api.updateProject(project.id, settings);
      savedKey.current = settingsKey;
      onProjectChange(updated);
      setSaveState('saved');
    } catch (err) {
      setSaveState('error');
      throw err;
    }
  };

  const valid = !sectionError && targetLangs.length > 0;
  useEffect(() => {
    if (!valid || isProcessing || settingsKey === savedKey.current) return;
    const t = setTimeout(() => { saveSettings().catch(() => {}); }, 700);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsKey, valid, isProcessing]);

  // Rough spend preview. Only shown when we know the duration being dubbed —
  // a URL source with no explicit range gives us nothing to multiply.
  // Ticked language ranges (a partial selection) are all that is sent.
  const partial = selection !== null && !selection.all;
  // Ticked ranges, or the whole video with long silences cut out, are sent instead of the video.
  const sendsRanges = selection !== null && (partial || (selection.skipSilence && selection.seconds < (duration ?? 0) - 0.5));
  const billedSeconds = sendsRanges
    ? useSection ? null : selection!.seconds
    : sectionLength !== null ? sectionLength : useSection ? null : duration;
  const ttsFlash = ttsModel === 'flash';
  const creditsPerMin =
    dubModel === 'tts'
      ? TTS_CHARS_PER_MIN * (ttsFlash ? 0.5 : 1)
      : dubModel === 'v1'
        ? v1Watermark ? V1_CREDITS_PER_MIN.watermark : V1_CREDITS_PER_MIN.clean
        : CREDITS_PER_MIN_PER_LANG;
  const usdPerMin =
    dubModel === 'tts'
      ? (TTS_CHARS_PER_MIN / 1000) * (ttsFlash ? TTS_USD_PER_1K.flash : TTS_USD_PER_1K.standard)
      : dubModel === 'v1' ? (v1Watermark ? USD_PER_MIN.v1Watermark : USD_PER_MIN.v1) : USD_PER_MIN.v2;
  const billedMinutes = billedSeconds && targetLangs.length > 0 ? (billedSeconds / 60) * targetLangs.length : null;
  const creditEstimate = billedMinutes !== null ? Math.round(billedMinutes * creditsPerMin) : null;
  const usdEstimate = billedMinutes !== null ? billedMinutes * usdPerMin : null;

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

  const failedLangs = languages.filter((l) => l.status === 'failed');

  const visibleStages = (dubModel === 'tts' ? TTS_STAGES : STAGES).filter((s) => !s.rangeOnly || useSection);
  const stageIndex = visibleStages.findIndex((s) => s.match.includes(status));

  return (
    <>
    <div className="sheet" data-armed={hasSource ? 'yes' : 'no'}>
      <header className="masthead">
        <p className="eyebrow">
          <button
            type="button"
            className="again"
            onClick={onBack}
            style={{ marginRight: '12px', padding: '2px 10px' }}
          >
            ← Projects
          </button>
          project · {saveState === 'saving' ? 'saving…' : saveState === 'error' ? 'save failed' : 'saved'}
        </p>
        <h1 className="lede">
          <span>{project.name}</span>
        </h1>
        {project.description && (
          <p style={{ opacity: 0.7, margin: '8px 0 0', maxWidth: '60ch' }}>{project.description}</p>
        )}
      </header>

      <main className="workspace">
        {videoPreview && panel === 'replace' && (
          <AddVideo project={project} onAdded={onVideoChanged} onCancel={() => setPanel(null)} />
        )}
        {videoPreview && panel === 'trim' && (
          <TrimPanel
            project={project}
            duration={duration}
            getCurrent={() => videoRef.current?.currentTime ?? null}
            onScrub={seekTo}
            onTrimmed={onVideoChanged}
            onClose={() => setPanel(null)}
          />
        )}

        {videoPreview ? (
          <LanguageTimeline
            key={videoPreview}
            projectId={project.id}
            currentTime={currentTime}
            videoDuration={duration}
            onSeek={seekTo}
            onSelection={setSelection}
            onSkipRanges={(r) => { skipRef.current = r; }}
            costPerMin={{ credits: creditsPerMin, usd: usdPerMin }}
            targetCount={targetLangs.length}
            langName={nameOf}
            langOptions={SOURCE_LANGUAGES.filter((l) => l.code !== 'auto')}
            spokenLangs={project.spoken_langs ?? []}
            onSpokenChange={(langs) => {
              onProjectChange({ ...project, spoken_langs: langs });
              api.updateProject(project.id, { spoken_langs: langs }).then(onProjectChange).catch(() => {});
            }}
            player={
              <div className="player" ref={playerRef}>
                <div className="player-info">
                  <b>{videoMeta?.name}</b>
                  <span>
                    {videoMeta && `${(videoMeta.size / (1024 * 1024)).toFixed(1)} MB`}
                    {duration !== null && ` · ${formatClock(duration)}`}
                  </span>
                  {!isProcessing && (
                    <span style={{ marginLeft: 'auto', display: 'flex', gap: 8 }}>
                      <button type="button" className="again"
                        onClick={() => setPanel(panel === 'trim' ? null : 'trim')}>
                        Trim video
                      </button>
                      <button type="button" className="again"
                        onClick={() => setPanel(panel === 'replace' ? null : 'replace')}>
                        Replace video
                      </button>
                    </span>
                  )}
                </div>
                <video
                  ref={videoRef}
                  src={videoPreview}
                  muted={muted}
                  onClick={togglePlay}
                  onPlay={() => setPlaying(true)}
                  onPause={() => setPlaying(false)}
                  onRateChange={(e) => setRate(e.currentTarget.playbackRate)}
                  onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                  onLoadedMetadata={(e) => {
                    setDuration(e.currentTarget.duration);
                    e.currentTarget.playbackRate = rate;
                  }}
                />
                <div className="player-controls">
                  <button type="button" onClick={togglePlay} aria-label={playing ? 'Pause' : 'Play'} title="Play / pause (Space)">
                    {playing ? (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" /><rect x="14" y="5" width="4" height="14" /></svg>
                    ) : (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><polygon points="7,4 20,12 7,20" /></svg>
                    )}
                  </button>
                  <button type="button" onClick={() => seekBy(-5)} title="Back 5 s (←)">−5s</button>
                  <button type="button" onClick={() => seekBy(5)} title="Forward 5 s (→)">+5s</button>
                  <span className="player-time">
                    {formatClock(currentTime)} / {duration !== null ? formatClock(duration) : '--:--'}
                  </span>
                  <span style={{ marginLeft: 'auto' }} />
                  <select
                    value={rate}
                    onChange={(e) => changeRate(Number(e.target.value))}
                    aria-label="Playback speed"
                    title="Playback speed (< and >)"
                  >
                    {SPEEDS.map((r) => (
                      <option key={r} value={r}>{r}×</option>
                    ))}
                  </select>
                  <button type="button" onClick={() => setMuted((m) => !m)} title="Mute (M)">
                    {muted ? 'Muted' : 'Sound'}
                  </button>
                  <button type="button" onClick={toggleFullscreen} title="Fullscreen (F)">⛶</button>
                </div>
              </div>
            }
          />
        ) : (
          <AddVideo project={project} onAdded={onVideoChanged} />
        )}

        {hasSource && (
          <section className="settings">
            <div className="settings-col">
          <div style={{ display: 'flex', gap: '24px', flexWrap: 'wrap' }}>
            {hasSource && (
              <div style={{ flex: 2, minWidth: '300px', display: 'flex', gap: '16px' }}>
                <label className="field" style={{ flex: 1 }}>
                  <span>Source Lang</span>
                  <select
                    value={sourceLang}
                    onChange={(e) => setSourceLang(e.target.value)}
                    disabled={isProcessing}
                  >
                    {SOURCE_LANGUAGES.map((l) => (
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
                  {creditEstimate !== null && ` · ~${creditEstimate.toLocaleString()} credits (about $${usdEstimate!.toFixed(2)})`}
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
            </div>
            <div className="settings-col">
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
                <p className="row-label">Dubbing model</p>
                <div className="row-body">
                  <div className="radios" role="radiogroup" aria-label="Dubbing model">
                    {([
                      ['v2', 'v2 · best quality', 'about $2.20 per minute per language'],
                      ['v1', 'v1 · cheaper', v1Watermark ? 'about $0.33 per minute (watermark)' : 'about $0.50 per minute'],
                      ['tts', 'Translate + voice clone · cheapest', ttsFlash ? 'about $0.04 per 1,000 characters (~$0.04 a minute)' : 'about $0.08 per 1,000 characters (~$0.07 a minute)'],
                    ] as const).map(([v, name, note]) => (
                      <label key={v} className="radio" data-on={dubModel === v}>
                        <input type="radio" name="dub-model" checked={dubModel === v} disabled={isProcessing}
                          onChange={() => setDubModel(v)} />
                        <span>{name}</span><em>{note}</em>
                      </label>
                    ))}
                  </div>
                  {dubModel === 'tts' && (
                    <>
                      <label className="row-label" style={{ display: 'block', marginTop: 10 }}>
                        Speech model{' '}
                        <select value={ttsModel} disabled={isProcessing}
                          onChange={(e) => setTtsModel(e.target.value as 'auto' | 'flash' | 'v3')}>
                          <option value="auto">Automatic (best that speaks the language)</option>
                          <option value="flash">Flash (half price; no Malayalam)</option>
                          <option value="v3">v3 (newest; the only one for Malayalam)</option>
                        </select>
                      </label>
                      <label className="check" style={{ marginTop: 8 }}>
                        <input type="checkbox" checked={voiceConsent} disabled={isProcessing}
                          onChange={(e) => setVoiceConsent(e.target.checked)} />
                        <span>I have the right to clone the voice of the speaker(s) in this video</span>
                      </label>
                      <p className="readout" style={{ marginTop: 8 }}>
                        Translates the transcript (Google) and speaks it in one voice cloned from the video, placed over
                        the original audio only in the ticked parts: no background sound, one voice for everyone. Needs a
                        transcript with words (use “Write the words” with Scribe or Whisper medium). The voice is
                        removed from your ElevenLabs account afterwards. It runs in steps on the dub timeline: Translate, then Dub, then Export.
                      </p>
                    </>
                  )}
                  {dubModel === 'v1' && (
                    <>
                      <label className="check" style={{ marginTop: 8 }}>
                        <input type="checkbox" checked={v1Watermark} disabled={isProcessing}
                          onChange={(e) => setV1Watermark(e.target.checked)} />
                        <span>Allow a watermark (cheaper)</span>
                      </label>
                      <p className="readout" style={{ marginTop: 8 }}>
                        v1 has not been checked with Malayalam as the source language, is mono, and each target
                        language is uploaded and billed separately. Use “Test dub” first.
                      </p>
                    </>
                  )}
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
            </div>
            <div className="settings-col">
              <section className="control-group" style={{ borderBottom: 'none' }}>
                <div className="render-actions">
                  {status === 'idle' && (
                    <button
                      type="button"
                      className="go"
                      onClick={() => (dubModel === 'tts' ? handleTranslate() : handleConvert())}
                      disabled={!!sectionError || targetLangs.length === 0 || selection?.count === 0}
                    >
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <polyline points="16 3 21 3 21 8" />
                        <line x1="4" y1="20" x2="21" y2="3" />
                        <polyline points="21 16 21 21 16 21" />
                        <line x1="15" y1="15" x2="21" y2="21" />
                        <line x1="4" y1="4" x2="9" y2="9" />
                      </svg>
                      {dubModel === 'tts'
                        ? targetLangs.length === 1 ? `Translate to ${nameOf(targetLangs[0])}` : `Translate to ${targetLangs.length} languages`
                        : targetLangs.length === 1
                          ? `Dub to ${nameOf(targetLangs[0])}`
                          : `Dub to ${targetLangs.length} languages`}
                    </button>
                  )}

                  {status === 'idle' && dubModel !== 'tts' && (
                    <button
                      type="button"
                      className="again"
                      style={{ marginTop: 8 }}
                      onClick={() => handleConvert(30)}
                      disabled={!!sectionError || targetLangs.length === 0 || selection?.count === 0}
                      title="Dub only the first 30 seconds, into the first language, to hear a result before paying for all of it"
                    >
                      Test dub · first 30 s · {nameOf(targetLangs[0] ?? '')}
                      {` (about $${((30 / 60) * usdPerMin).toFixed(2)})`}
                    </button>
                  )}

                  {status === 'idle' && partial && selection!.count > 0 && (
                    <p className="readout" style={{ marginTop: '8px' }}>
                      Only the ticked parts are dubbed. The rest keeps its original audio.
                    </p>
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
                      <p className="readout">
                        {dubModel === 'tts' ? 'The voice is ready.' : 'The dub is ready.'} Preview it and export it on the dub timeline below.
                      </p>
                      {failedLangs.length > 0 && (
                        <p className="readout bad" style={{ marginTop: '8px' }}>
                          {failedLangs.map((l) => nameOf(l.lang)).join(', ')} did not finish. The rest are ready.
                        </p>
                      )}
                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%', marginTop: '10px' }}>
                        Back to settings
                      </button>
                    </div>
                  )}

                  {status === 'cancelled' && (
                    <div className="failure">
                      <p>Workflow was cancelled.</p>
                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%' }}>
                        Dub again
                      </button>
                    </div>
                  )}

                  {status === 'failed' && (
                    <div className="failure">
                      <p>{error || 'The dub stopped before it finished.'}</p>
                      <button type="button" className="again" onClick={handleReset} style={{ width: '100%' }}>
                        Dub again
                      </button>
                    </div>
                  )}
                </div>
              </section>
            </div>
          </section>
        )}

        {hasSource && (
          <DubTimeline
            project={{ ...project, dubbing_model: dubModel, voice_consent: voiceConsent }}
            videoRef={videoRef}
            jobStatus={status}
            busy={isProcessing}
            nameOf={nameOf}
            onSpeak={() => startDubJob(() => api.dubSpeak(project.id))}
            onRegenerate={(lang, line) => startDubJob(() => api.dubRegenerate(project.id, lang, line))}
            outputType={outputType}
            wantSubtitles={wantSubtitles}
            onSeek={seekTo}
            refresh={dubTick}
          />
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
      </main>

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
                ...(approval.dubbing_model === 'tts' && approval.characters !== null
                  ? [['Characters to speak', approval.characters.toLocaleString(), '#f0c040']] as [string, string, string][]
                  : []),
                ['Estimated credits needed', `~${approval.estimated_credits.toLocaleString()}`, '#f0c040'],
                ['Your current balance', approval.credits_remaining.toLocaleString(),
                  approval.credits_remaining >= approval.estimated_credits ? '#5af0a0' : '#f05a5a'],
                ['After this job', Math.max(0, approval.credits_remaining - approval.estimated_credits).toLocaleString(),
                  approval.credits_remaining >= approval.estimated_credits ? '#aaa' : '#f05a5a'],
                ['Approx. cost', approval.estimated_usd !== null
                  ? `~$${approval.estimated_usd.toFixed(2)} at the API price (${approval.dubbing_model})`
                  : `~$${((approval.estimated_credits / 100000) * 5.79).toFixed(2)}`, '#aaa'],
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