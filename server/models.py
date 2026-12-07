"""Pydantic models for the video translator pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# The UI's sentinel for "let ElevenLabs work out the source language". The API
# has no such value — it auto-detects when source_language is absent, and
# rejects the literal string as an invalid language tag.
AUTO_DETECT = "auto"


class OutputType(str, Enum):
    """Whether the pipeline should produce a full video or audio-only output."""

    VIDEO = "video"
    AUDIO = "audio"


class JobStatus(str, Enum):
    """All possible states a translation job can pass through."""

    UPLOADING = "uploading"
    DOWNLOADING_URL = "downloading_url"
    TRIMMING = "trimming"
    AWAITING_APPROVAL = "awaiting_approval"
    SUBMITTING = "submitting"
    TRANSCRIBING = "transcribing"
    TRANSLATING = "translating"
    DUBBING = "dubbing"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# ElevenLabs dubbing models
# ---------------------------------------------------------------------------


class DubbingProject(BaseModel):
    project_id: str
    status: str
    language_ids: list[str] = []
    duration_sec: Optional[float] = None
    has_video: Optional[bool] = None
    error: Optional[str] = None
    warnings: list[str] = []


class DubbingLanguage(BaseModel):
    language_id: str
    status: str
    lossless_audio_url: Optional[str] = None
    error: Optional[str] = None
    warnings: list[str] = []


class TranscriptSegment(BaseModel):
    id: str
    speaker_id: Optional[str] = None
    start_s: float
    end_s: float
    source_text: Optional[str] = None
    translation: Optional[str] = None
    # Spoken language of this segment, when something has worked it out
    # (local transcription, or a script check). Dubbing transcripts omit it.
    lang: Optional[str] = None
    # How far to trust source_text, 0..1, when the speech model could tell
    # (None = unknown). Low values are shown greyed out.
    confidence: Optional[float] = None


# ---------------------------------------------------------------------------
# Job model (depends on TranscriptSegment above)
# ---------------------------------------------------------------------------


class LanguageOutputStatus(str, Enum):
    """Per-language lifecycle, tracked independently of the parent job."""

    PENDING = "pending"
    DUBBING = "dubbing"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    COMPLETED = "completed"
    FAILED = "failed"


class LanguageOutput(BaseModel):
    """One target language within a job.

    A job fans out over N of these. They succeed or fail independently — one
    language failing does not sink the others, so a 5-language batch that
    loses one still delivers four.
    """

    lang: str
    language_id: Optional[str] = None
    status: LanguageOutputStatus = LanguageOutputStatus.PENDING
    progress: float = 0.0  # 0..1 within this language's share of the job
    output_path: Optional[str] = None
    srt_path: Optional[str] = None
    vtt_path: Optional[str] = None
    segments: list[TranscriptSegment] = []
    error: Optional[str] = None


class DubRange(BaseModel):
    """A stretch of the source video to dub, in seconds on its own timeline."""

    start: float
    end: float
    lang: Optional[str] = None


class Job(BaseModel):
    """Represents a single video-translation job."""

    id: str
    status: JobStatus = JobStatus.UPLOADING
    progress: int = 0
    video_path: str = ""
    source_lang: str = "ml"
    target_langs: list[str] = ["en"]
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    source_url: Optional[str] = None
    # When set, only these ranges are dubbed; the rest keeps its original audio.
    dub_ranges: Optional[list[DubRange]] = None
    # Subtitle files come free with the dubbing transcript, so they are written
    # unless the caller says they are not wanted.
    # "v2": the project API (voice cloning, best quality). "v1": the older single-call
    # API, about 4-7x cheaper per minute; one upload per language.
    # "tts": translate the transcript and speak it in a cloned voice (billed per character).
    dubbing_model: str = "v2"
    watermark: bool = False  # v1 only: a watermark makes it cheaper
    # tts only: the transcript lines to speak (inside the ticked ranges) and the
    # text-to-speech model choice ("auto", "flash" or "v3").
    tts_model: str = "auto"
    # "full": a normal dubbing run. "speak": only speak the saved translated lines (voice-clone dub step).
    step: str = "full"
    # Keep the dubbed track on the project and stop before the video mux (Export does that).
    hold_export: bool = False
    line_ids: Optional[list[str]] = None  # speak only these lines (regenerate)
    auto_approve: bool = False  # skip the approval pause (one-line regenerate)
    characters: Optional[int] = None  # translated characters to be spoken (the tts estimate)
    subtitles: bool = True
    # Whether to produce a full dubbed video or just the translated audio track.
    output_type: OutputType = OutputType.VIDEO
    project_id: Optional[str] = None  # the ElevenLabs dubbing project
    app_project_id: Optional[str] = None  # our own Project this job belongs to
    merge_source_path: Optional[str] = None
    outputs: list[LanguageOutput] = []
    source_srt_path: Optional[str] = None
    transcript_segments: list[TranscriptSegment] = []
    output_path: Optional[str] = None
    bundle_path: Optional[str] = None
    error: Optional[str] = None
    estimated_credits: Optional[int] = None
    estimated_usd: Optional[float] = None  # at the API's per-minute price for the model
    credits_remaining: Optional[int] = None
    created_at: datetime = Field(default_factory=datetime.now)

    @property
    def source_label(self) -> str:
        """Filename-safe name for the source track.

        With auto-detection there is nothing to name it after: the API reports
        source_language as null precisely when it detected the language itself,
        so it never tells us what it found.
        """
        return "original" if self.source_lang == AUTO_DETECT else self.source_lang

    def output_for(self, lang: str) -> Optional[LanguageOutput]:
        return next((o for o in self.outputs if o.lang == lang), None)

    def completed_outputs(self) -> list[LanguageOutput]:
        return [
            o
            for o in self.outputs
            if o.status == LanguageOutputStatus.COMPLETED and o.output_path
        ]


# ---------------------------------------------------------------------------
# Request / Response helpers
# ---------------------------------------------------------------------------


class ConvertUrlRequest(BaseModel):
    """Body for POST /api/convert-url."""

    url: str
    source_lang: Optional[str] = None
    target_langs: Optional[list[str]] = None
    # Retained so older clients posting a single language keep working.
    target_lang: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    subtitles: Optional[bool] = None
    output_type: Optional[OutputType] = None

    def resolved_targets(self) -> Optional[list[str]]:
        # An explicitly empty list is a request for nothing, not an absent
        # field — it must be rejected rather than quietly defaulting.
        if self.target_langs is not None:
            return self.target_langs
        if self.target_lang:
            return [self.target_lang]
        return None


class LanguageStatusResponse(BaseModel):
    lang: str
    status: str
    progress: int
    has_output: bool = False
    has_subtitles: bool = False
    error: Optional[str] = None


class JobStatusResponse(BaseModel):
    id: str
    status: str
    progress: int
    error: Optional[str] = None
    has_output: bool = False
    languages: list[LanguageStatusResponse] = []
    completed_count: int = 0
    total_count: int = 0
    estimated_credits: Optional[int] = None
    estimated_usd: Optional[float] = None
    characters: Optional[int] = None
    dubbing_model: str = "v2"
    credits_remaining: Optional[int] = None


class ConvertResponse(BaseModel):
    job_id: str
    status: str
    message: str = "Conversion started"


class ProjectCreate(BaseModel):
    name: str
    description: str = ""
    source_lang: str = "ml"
    target_langs: list[str] = ["en"]
    subtitles: bool = True
    output_type: OutputType = OutputType.VIDEO
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    spoken_langs: list[str] = []
    dubbing_model: str = "v2"
    v1_watermark: bool = False
    tts_model: str = "auto"
    voice_consent: bool = False


class ProjectUpdate(BaseModel):
    """Partial update; only fields present in the request body are applied."""

    name: Optional[str] = None
    description: Optional[str] = None
    source_lang: Optional[str] = None
    target_langs: Optional[list[str]] = None
    subtitles: Optional[bool] = None
    output_type: Optional[OutputType] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    # Languages spoken in the video; limits what local transcription picks from.
    spoken_langs: Optional[list[str]] = None
    dubbing_model: Optional[str] = None
    v1_watermark: Optional[bool] = None
    tts_model: Optional[str] = None
    voice_consent: Optional[bool] = None


class ProjectResponse(BaseModel):
    id: str
    name: str
    description: str
    source_lang: str
    target_langs: list[str]
    spoken_langs: list[str] = []
    dubbing_model: str = "v2"
    v1_watermark: bool = False
    tts_model: str = "auto"
    voice_consent: bool = False
    subtitles: bool
    output_type: str
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    source_url: Optional[str] = None
    video_filename: Optional[str] = None
    video_size: Optional[int] = None
    has_video: bool = False
    last_job_id: Optional[str] = None
    # For the project list: where the work stands.
    transcript_status: str = "none"  # none | running | done | failed
    transcript_engine: Optional[str] = None
    transcript_langs: list[str] = []  # languages found, most speech first
    dub_status: str = "none"  # none | running | awaiting_approval | completed | failed | cancelled
    dub_langs: list[str] = []  # target languages finished in the last dub
    created_at: str
    updated_at: str


