"""Project routes — create a project, attach its one video, start dubbing."""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import uuid
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Request, Body, BackgroundTasks, File, Form, UploadFile
from pydantic import BaseModel
from fastapi.responses import FileResponse, JSONResponse

from server import db, paths
from server.models import (
    ConvertResponse,
    DubRange,
    OutputType,
    ProjectCreate,
    ProjectResponse,
    ProjectUpdate,
    TranscriptSegment,
)
from server.services import langdetect, scribe_stt, whisper_stt
from server.services import ranges as rng
from server.services.ffmpeg_utils import extract_audio_wav, get_video_duration, trim_video
from server.services.ytdlp import DownloadCancelled, download_video, get_video_info
from server.routes import MAX_TARGET_LANGS
from server.services.pipeline import create_job, get_job, run_pipeline

router = APIRouter(prefix="/api/projects")

ALLOWED_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
_TERMINAL = ("completed", "failed", "cancelled")


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _progress_summary(p: dict[str, Any]) -> dict[str, Any]:
    """Transcript and dub state in a form the project list can show."""
    a = p.get("analysis") or {}
    status = a.get("status") or "none"
    secs: dict[str, float] = {}
    if status == "done":
        for r in a.get("ranges", []):
            secs[r["lang"]] = secs.get(r["lang"], 0.0) + (r["end"] - r["start"])
    dub, dub_langs = "none", []
    job = get_job(p["last_job_id"]) if p.get("last_job_id") else None
    if job:
        v = job.status.value
        dub = v if v in _TERMINAL else "awaiting_approval" if v == "awaiting_approval" else "running"
        dub_langs = [o.lang for o in job.completed_outputs()]
    return {
        "transcript_status": status,
        "transcript_engine": a.get("engine") if status == "done" else None,
        "transcript_langs": sorted(secs, key=lambda l: -secs[l]),
        "dub_status": dub,
        "dub_langs": dub_langs,
    }


def _to_response(p: dict[str, Any]) -> ProjectResponse:
    has_video = bool(p["video_path"] and os.path.isfile(p["video_path"]))
    extra = _progress_summary(p)
    return ProjectResponse(
        **extra,
        **{k: p[k] for k in (
            "id", "name", "description", "source_lang", "target_langs", "spoken_langs", "subtitles",
            "dubbing_model", "v1_watermark", "tts_model", "voice_consent",
            "output_type", "start_time", "end_time", "source_url", "video_filename",
            "video_size", "last_job_id", "created_at", "updated_at",
        )},
        has_video=has_video,
    )


def _check_settings(
    langs: Optional[list[str]], start: Optional[float], end: Optional[float]
) -> Optional[str]:
    if langs is not None:
        unique = list(dict.fromkeys(langs))
        if not unique:
            return "Select at least one target language"
        if len(unique) > MAX_TARGET_LANGS:
            return f"At most {MAX_TARGET_LANGS} target languages per job"
    if start is not None and start < 0:
        return "start_time must be non-negative"
    if start is not None and end is not None and end <= start:
        return "end_time must be greater than start_time"
    return None


@router.post("", response_model=ProjectResponse)
async def create_project(body: ProjectCreate):
    name = body.name.strip()
    if not name:
        return _error(400, "Project name is required")
    err = _check_settings(body.target_langs, body.start_time, body.end_time)
    if err:
        return _error(400, err)
    project = db.create_project(
        name,
        description=body.description.strip(),
        source_lang=body.source_lang,
        target_langs=list(dict.fromkeys(body.target_langs)),
        spoken_langs=list(dict.fromkeys(body.spoken_langs)),
        subtitles=body.subtitles,
        output_type=body.output_type.value,
        start_time=body.start_time,
        end_time=body.end_time,
    )
    return _to_response(project)


@router.get("", response_model=list[ProjectResponse])
async def list_projects():
    return [_to_response(p) for p in db.list_projects()]


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(project_id: str):
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    return _to_response(project)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(project_id: str, body: ProjectUpdate):
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")

    # Only fields the client actually sent; an explicit null clears a time bound.
    changes = body.model_dump(exclude_unset=True)
    for required in ("name", "source_lang", "target_langs", "subtitles", "output_type",
                     "dubbing_model", "v1_watermark", "tts_model", "voice_consent"):
        if required in changes and changes[required] is None:
            return _error(400, f"{required} cannot be null")
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            return _error(400, "Project name is required")
    if "description" in changes:
        changes["description"] = (changes["description"] or "").strip()
    if "target_langs" in changes:
        changes["target_langs"] = list(dict.fromkeys(changes["target_langs"]))
    if "spoken_langs" in changes:
        changes["spoken_langs"] = list(dict.fromkeys(changes["spoken_langs"] or []))
    if "dubbing_model" in changes and changes["dubbing_model"] not in ("v1", "v2", "tts"):
        return _error(400, "dubbing_model must be v1, v2 or tts")
    if "tts_model" in changes and changes["tts_model"] not in ("auto", "flash", "v3"):
        return _error(400, "tts_model must be auto, flash or v3")
    if "output_type" in changes:
        changes["output_type"] = OutputType(changes["output_type"]).value

    err = _check_settings(
        changes.get("target_langs"),
        changes.get("start_time", project["start_time"]),
        changes.get("end_time", project["end_time"]),
    )
    if err:
        return _error(400, err)

    updated = db.update_project(project_id, **changes) if changes else project
    return _to_response(updated)  # type: ignore[arg-type]


def _job_is_active(job_id: Optional[str]) -> bool:
    job = get_job(job_id) if job_id else None
    return bool(job and job.status.value not in _TERMINAL)


@router.delete("/{project_id}")
async def delete_project(project_id: str):
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    if _job_is_active(project["last_job_id"]):
        return _error(409, "A dubbing job is still running; cancel it first")
    db.delete_project(project_id)
    shutil.rmtree(paths.project_dir(project_id), ignore_errors=True)
    return {"message": "Project deleted"}


class TrimRange(BaseModel):
    start: Optional[float] = None
    end: Optional[float] = None


class VideoUrlBody(BaseModel):
    url: str
    start: Optional[float] = None
    end: Optional[float] = None
    height: Optional[int] = None  # tallest picture to download, e.g. 720


class TranscribeBody(BaseModel):
    text: bool = True  # False: find the language timeline only, no transcript text
    engine: str = "whisper"  # or "elevenlabs" (Scribe, billed per hour)
    model: Optional[str] = None  # Whisper size; ignored for elevenlabs
    # A language change shorter than this many seconds, between two stretches of
    # the same other language, is relabelled to that language. 0 turns it off.
    min_run: float = 5.0


WHISPER_SIZES = ("tiny", "base", "small", "medium")


class VideoUrlInfoBody(BaseModel):
    url: str


_END_SLACK = 0.05  # an end this close to the video's end means "to the end"


def _check_trim(
    start: Optional[float], end: Optional[float], duration: float
) -> tuple[Optional[tuple[float, Optional[float]]], Optional[str]]:
    """Validate a part-of-the-video request against the video's length.

    Returns ``(None, None)`` when the whole video is wanted (nothing to cut),
    ``((start, end_or_None), None)`` for a real trim, or ``(None, message)``.
    """
    s = 0.0 if start is None else start
    if s < 0:
        return None, "Start must be 0 or more"
    if end is not None and end <= s:
        return None, "End must come after start"
    if s >= duration - _END_SLACK:
        return None, f"Start must be before the end of the video ({duration:.1f}s)"
    e = None if end is None or end >= duration - _END_SLACK else end
    if s <= 0 and e is None:
        return None, None
    if (e if e is not None else duration) - s < rng.MIN_RANGE_S:
        return None, "The selected part is too short"
    return (s, e), None


def _clear_old_sources(pdir: str, keep: str) -> None:
    for name in os.listdir(pdir):
        path = os.path.join(pdir, name)
        if name.startswith("source.") and path != keep and os.path.isfile(path):
            os.remove(path)


async def _install_video(
    project: dict[str, Any],
    src: str,
    tmpdir: str,
    filename: str,
    source_url: Optional[str],
    start: Optional[float],
    end: Optional[float],
):
    """Make *src* the project's one video, trimmed first if a part was asked for.

    Returns the updated project dict, or a JSONResponse on a bad request. The
    new file is built beside the old one and swapped in, so a failure keeps the
    existing video. Anything tied to the old video's timeline (transcript,
    "dub part of video" range) is cleared.
    """
    try:
        duration = await get_video_duration(src)
    except Exception:
        return _error(400, "Could not read this as a video file")
    trim, err = _check_trim(start, end, duration)
    if err:
        return _error(400, err)

    staged, ext = src, os.path.splitext(src)[1].lower()
    if trim:
        staged = await trim_video(src, tmpdir, trim[0], trim[1])
        ext = ".mp4"

    pdir = paths.project_dir(project["id"])
    dest = os.path.join(pdir, f"source{ext}")
    os.replace(staged, dest)
    _clear_old_sources(pdir, dest)
    return db.update_project(
        project["id"],
        video_filename=os.path.basename(filename) or f"source{ext}",
        video_path=dest,
        video_size=os.path.getsize(dest),
        source_url=source_url,
        analysis=None,
        start_time=None,
        end_time=None,
    )


def _new_tmpdir(project_id: str) -> str:
    tmpdir = os.path.join(paths.project_dir(project_id), f".tmp-{uuid.uuid4().hex}")
    os.makedirs(tmpdir, exist_ok=True)
    return tmpdir


def _video_guard(project_id: str):
    """(project, None) if the video may change, else (None, error response)."""
    project = db.get_project(project_id)
    if not project:
        return None, _error(404, "Project not found")
    if _job_is_active(project["last_job_id"]):
        return None, _error(409, "A dubbing job is still running; cancel it first")
    return project, None


@router.post("/{project_id}/video", response_model=ProjectResponse)
async def upload_video(
    project_id: str,
    video: UploadFile = File(...),
    start: Optional[float] = Form(None),
    end: Optional[float] = Form(None),
):
    """Attach the project's video, replacing any earlier one.

    ``start`` / ``end`` (seconds) save only that part of the upload.
    """
    project, bad = _video_guard(project_id)
    if bad:
        return bad
    ext = os.path.splitext(video.filename or "")[1].lower()
    if ext not in ALLOWED_EXTS:
        return _error(400, "Only video files are allowed (mp4, mov, avi, mkv, webm)")

    tmpdir = _new_tmpdir(project_id)
    try:
        src = os.path.join(tmpdir, f"upload{ext}")
        with open(src, "wb") as f:
            shutil.copyfileobj(video.file, f)
        result = await _install_video(
            project, src, tmpdir, video.filename or f"source{ext}", None, start, end
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return result if isinstance(result, JSONResponse) else _to_response(result)


@router.post("/{project_id}/video/url/info")
async def video_url_info(project_id: str, body: VideoUrlInfoBody):
    """Look a link up: title, length and the resolutions it offers."""
    if not db.get_project(project_id):
        return _error(404, "Project not found")
    url = body.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        return _error(400, "Enter a full link starting with http:// or https://")
    try:
        got = await asyncio.to_thread(get_video_info, url)
    except Exception as exc:
        return _error(400, str(exc) or "Could not read that link")
    return {
        "title": got.title,
        "duration": got.duration,
        "platform": got.platform,
        "qualities": got.qualities,
    }


@router.post("/{project_id}/video/url", response_model=ProjectResponse)
async def add_video_from_url(project_id: str, body: VideoUrlBody, request: Request):
    """Download a video from a link and save it as the project's video."""
    project, bad = _video_guard(project_id)
    if bad:
        return bad
    url = body.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        return _error(400, "Enter a full link starting with http:// or https://")

    tmpdir = _new_tmpdir(project_id)
    try:
        try:
            stop = threading.Event()
            task = asyncio.create_task(asyncio.to_thread(
                download_video, url, os.path.join(tmpdir, "dl"), body.height, stop.is_set))
            try:
                # Cancel in the browser drops the connection; stop the download then.
                while not task.done():
                    await asyncio.wait({task}, timeout=0.5)
                    if not task.done() and await request.is_disconnected():
                        stop.set()
                        break
                got = await task
            except DownloadCancelled:
                return _error(499, "Download cancelled")
        except Exception as exc:
            return _error(400, str(exc) or "Download failed")
        name = f"{got.title}{os.path.splitext(got.path)[1]}"
        result = await _install_video(project, got.path, tmpdir, name, url, body.start, body.end)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return result if isinstance(result, JSONResponse) else _to_response(result)


@router.post("/{project_id}/video/trim", response_model=ProjectResponse)
async def trim_saved_video(project_id: str, body: TrimRange):
    """Keep only a part of the saved video. This replaces the saved file."""
    project, bad = _video_guard(project_id)
    if bad:
        return bad
    path = project["video_path"]
    if not (path and os.path.isfile(path)):
        return _error(400, "Add a video to this project first")

    tmpdir = _new_tmpdir(project_id)
    try:
        try:
            duration = await get_video_duration(path)
        except Exception:
            return _error(400, "Could not read the saved video")
        trim, err = _check_trim(body.start, body.end, duration)
        if err:
            return _error(400, err)
        if trim is None:
            return _error(400, "That is the whole video — nothing to trim")
        result = await _install_video(
            project, path, tmpdir, project["video_filename"] or "source.mp4", project["source_url"],
            body.start, body.end,
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return result if isinstance(result, JSONResponse) else _to_response(result)


@router.get("/{project_id}/video")
async def stream_video(project_id: str):
    project = db.get_project(project_id)
    if not project or not project["video_path"] or not os.path.isfile(project["video_path"]):
        return _error(404, "Video not found")
    return FileResponse(project["video_path"], filename=project["video_filename"])


def _selected_ranges(analysis: Optional[dict]) -> Optional[list[DubRange]]:
    """The ranges ticked for dubbing, or None to dub the whole video.

    None when there is no transcript, or when every range is ticked (then the
    whole video is dubbed exactly as before). An empty list means the user
    unticked everything.
    """
    if not analysis or analysis.get("status") != "done" or not analysis.get("ranges"):
        return None
    ranges = analysis["ranges"]
    chosen = [r for r in ranges if r.get("selected", True)]
    if len(chosen) == len(ranges):
        return None
    return [DubRange(start=r["start"], end=r["end"], lang=r.get("lang")) for r in chosen]


def _plan(analysis: Optional[dict], skip_silence: bool) -> list[dict]:
    """What would be dubbed, per timeline range: its parts and the seconds they add up to."""
    out = []
    spans = [(g["start_s"], g["end_s"]) for g in (analysis or {}).get("segments", [])]
    for r in (analysis or {}).get("ranges", []):
        parts = rng.speech_parts(r["start"], r["end"], spans) if skip_silence else [(r["start"], r["end"])]
        out.append({
            "id": r["id"], "lang": r["lang"], "selected": r.get("selected", True),
            "start": r["start"], "end": r["end"],
            "parts": [[round(a, 3), round(b, 3)] for a, b in parts],
            "seconds": round(sum(b - a for a, b in parts), 2),
        })
    return out


@router.get("/{project_id}/dub-plan")
async def dub_plan(project_id: str, skip_silence: bool = False):
    """The ranges that would be sent for dubbing, with and without the silence cut out."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    a = project["analysis"]
    if not a or a.get("status") != "done":
        return {"ranges": [], "seconds": 0, "seconds_with_silence": 0}
    plan = _plan(a, skip_silence)
    full = _plan(a, False)
    pick = lambda p: round(sum(r["seconds"] for r in p if r["selected"]), 2)
    return {"ranges": plan, "seconds": pick(plan), "seconds_with_silence": pick(full)}


class ConvertBody(BaseModel):
    # Dub only the first N seconds of what would be dubbed, into the first target
    # language: a cheap way to hear a result before paying for all of it.
    sample_s: Optional[float] = None
    # Leave out long pauses inside the ticked ranges (saves billed minutes).
    skip_silence: bool = False


MAX_SAMPLE_S = 120.0


def _sample_ranges(ranges: list[DubRange], seconds: float) -> list[DubRange]:
    """The first ``seconds`` of the given ranges, in order."""
    out, left = [], seconds
    for r in sorted(ranges, key=lambda r: r.start):
        if left <= 0:
            break
        take = min(r.end - r.start, left)
        if take > 0:
            out.append(DubRange(start=r.start, end=r.start + take, lang=r.lang))
            left -= take
    return out


@router.post("/{project_id}/convert", response_model=ConvertResponse)
async def convert_project(
    project_id: str,
    background_tasks: BackgroundTasks,
    body: Optional[ConvertBody] = Body(default=None),
):
    """Start dubbing the project's saved video with the project's settings."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    if not (project["video_path"] and os.path.isfile(project["video_path"])):
        return _error(400, "Add a video to this project first")
    if _job_is_active(project["last_job_id"]):
        return _error(409, "A dubbing job is already running for this project")

    tts = project["dubbing_model"] == "tts"
    if tts:
        return _error(400, "The voice clone method runs in steps: Translate first, then Dub, then Export")

    skip_silence = bool(body and body.skip_silence)
    if skip_silence and project["analysis"] and project["analysis"].get("status") == "done":
        chosen = [r for r in _plan(project["analysis"], True) if r["selected"]]
        dub_ranges = [DubRange(start=a, end=b, lang=r["lang"]) for r in chosen for a, b in r["parts"]]
        if not chosen:
            dub_ranges = []
    else:
        dub_ranges = _selected_ranges(project["analysis"])
    if dub_ranges == []:
        return _error(400, "Tick at least one language range to dub")

    targets = project["target_langs"]
    sample = body.sample_s if body else None
    if sample is not None:
        if not 1 <= sample <= MAX_SAMPLE_S:
            return _error(400, f"Test length must be between 1 and {int(MAX_SAMPLE_S)} seconds")
        whole = dub_ranges
        if whole is None:  # nothing ticked-out: the video, or the section chosen for dubbing
            try:
                length = await get_video_duration(project["video_path"])
            except Exception:
                return _error(400, "Could not read the saved video")
            start = project["start_time"] or 0.0
            end = min(project["end_time"] or length, length)
            whole = [DubRange(start=start, end=end)]
        dub_ranges = _sample_ranges(whole, sample)
        if not dub_ranges:
            return _error(400, "Nothing to test")
        targets = targets[:1]

    job_id = str(uuid.uuid4())
    job = create_job(
        job_id,
        project["video_path"],
        dub_ranges=dub_ranges,
        source_lang=project["source_lang"],
        target_langs=targets,
        start_time=project["start_time"],
        end_time=project["end_time"],
        subtitles=project["subtitles"],
        output_type=OutputType(project["output_type"]),
        app_project_id=project_id,
        dubbing_model=project["dubbing_model"],
        watermark=project["v1_watermark"],
        hold_export=True,  # the dubbed track is kept on the project; Export makes the video
    )
    db.update_project(project_id, last_job_id=job_id)
    background_tasks.add_task(run_pipeline, job_id)
    return ConvertResponse(
        job_id=job.id,
        status=job.status.value,
        message=(f"Test dub of {int(sample)} s into {job.target_langs[0]}" if sample is not None
                 else f"Dubbing into {len(job.target_langs)} language(s)"),
    )


# ---------------------------------------------------------------------------
# Transcription and the language timeline
# ---------------------------------------------------------------------------


class RangeEdit(BaseModel):
    id: str
    lang: Optional[str] = None
    selected: Optional[bool] = None


class LayoutRange(BaseModel):
    start: float
    end: float
    lang: str
    selected: bool = True


MIN_LAYOUT_S = 0.2


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _build_analysis(
    segments: list[TranscriptSegment], duration: Optional[float], source: str
) -> dict[str, Any]:
    langdetect.label_segments(segments)
    ordered = sorted(segments, key=lambda s: (s.start_s, s.end_s))
    end = max((s.end_s for s in ordered), default=0.0)
    return {
        "status": "done",
        "error": None,
        "source": source,
        "duration": max(duration or 0.0, end),
        "segments": [s.model_dump() for s in ordered],
        "ranges": langdetect.build_ranges(ordered),
        "updated_at": _now(),
    }


# Which transcription run is current for each project. Cancelling just forgets
# the run: the worker notices between chunks, stops, and its result is dropped.
_runs: dict[str, str] = {}


async def _run_transcribe(
    project_id: str, run_id: str, with_text: bool = True,
    engine: str = "whisper", model: Optional[str] = None, min_run: float = 0.0,
) -> None:
    """Background task: audio -> Whisper -> labelled segments -> saved ranges."""

    def current() -> bool:
        return _runs.get(project_id) == run_id

    wav = os.path.join(paths.project_dir(project_id), f"audio_{run_id[:8]}.wav")
    analysis = None
    try:
        project = db.get_project(project_id)
        if not project or not project["video_path"]:
            raise RuntimeError("Project has no video")
        duration = await get_video_duration(project["video_path"])
        await extract_audio_wav(project["video_path"], wav)
        if not current():
            return
        def progress(done: float, total: float, eta: Optional[float]) -> None:
            if not current():
                return
            latest = db.get_project(project_id)
            a = (latest or {}).get("analysis") or {}
            if a.get("status") == "running":  # not cancelled or replaced meanwhile
                a["progress"] = {"done": round(done, 1), "total": round(total, 1),
                                 "eta_s": None if eta is None else round(eta)}
                db.update_project(project_id, analysis=a)

        engine_mod = scribe_stt if engine == "elevenlabs" else whisper_stt
        segments = await engine_mod.transcribe(
            wav, allowed_langs=project.get("spoken_langs") or None,
            should_stop=lambda: not current(), on_progress=progress, with_text=with_text,
            model=model)
        langdetect.label_segments(segments)
        langdetect.absorb_short_runs(segments, min_run)
        analysis = _build_analysis(segments, duration, "whisper")
        analysis["min_run"] = min_run
        analysis["with_text"] = with_text
        analysis["engine"] = engine
        analysis["model"] = None if engine == "elevenlabs" else (model or os.getenv("WHISPER_MODEL", whisper_stt.DEFAULT_MODEL))
    except whisper_stt.TranscribeCancelled:
        return
    except Exception as exc:
        print(f"[{project_id}] Transcription failed: {exc!r}")
        analysis = {"status": "failed", "error": str(exc) or repr(exc), "updated_at": _now()}
    finally:
        if os.path.exists(wav):
            os.remove(wav)
    # Drop the result if the run was cancelled or replaced, or the project is gone.
    if current() and db.get_project(project_id):
        db.update_project(project_id, analysis=analysis)
        _runs.pop(project_id, None)


@router.post("/{project_id}/transcribe")
async def transcribe_project(
    project_id: str,
    background_tasks: BackgroundTasks,
    body: Optional[TranscribeBody] = Body(default=None),
):
    """Transcribe the saved video: locally with Whisper, or with ElevenLabs Scribe."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    engine = body.engine if body else "whisper"
    model = body.model if body else None
    if engine not in ("whisper", "elevenlabs"):
        return _error(400, "Engine must be whisper or elevenlabs")
    if body and not 0 <= body.min_run <= 60:
        return _error(400, "min_run must be between 0 and 60 seconds")
    if engine == "whisper" and model is not None and model not in WHISPER_SIZES:
        return _error(400, f"Whisper model must be one of: {', '.join(WHISPER_SIZES)}")
    if not (project["video_path"] and os.path.isfile(project["video_path"])):
        return _error(400, "Add a video to this project first")
    current = project["analysis"] or {}
    if current.get("status") == "running":
        return _error(409, "Transcription is already running")

    run_id = uuid.uuid4().hex
    _runs[project_id] = run_id
    # Keep a finished transcript aside so Cancel can bring it back.
    previous = current if current.get("status") == "done" else None
    db.update_project(
        project_id,
        analysis={"status": "running", "error": None, "updated_at": _now(), "previous": previous,
                  "engine": engine},
    )
    background_tasks.add_task(
        _run_transcribe, project_id, run_id, body.text if body else True, engine, model,
        body.min_run if body else 5.0)
    return {"status": "running"}


@router.post("/{project_id}/transcribe/cancel")
async def cancel_transcribe(project_id: str):
    """Stop a running transcription and restore what was there before."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    current = project["analysis"] or {}
    if current.get("status") != "running":
        return current or {"status": "none"}  # nothing running: no-op
    _runs.pop(project_id, None)
    previous = current.get("previous")
    db.update_project(project_id, analysis=previous)
    return previous or {"status": "none"}


@router.get("/{project_id}/analysis")
async def get_analysis(project_id: str):
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    analysis = project["analysis"] or {"status": "none"}
    return {k: v for k, v in analysis.items() if k != "previous"}


@router.post("/{project_id}/analysis/import")
async def import_transcript(project_id: str, body: Any = Body(...)):
    """Build the timeline from an existing dubbing-format transcript.json."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    raw = body.get("segments") if isinstance(body, dict) else body
    if not isinstance(raw, list) or not raw:
        return _error(400, "Expected a non-empty list of segments")

    segments: list[TranscriptSegment] = []
    try:
        for i, item in enumerate(raw):
            item = dict(item)
            item.setdefault("id", f"s{i}")
            if "source_text" not in item and "text" in item:
                item["source_text"] = item["text"]
            item.setdefault("speaker_id", None)
            segments.append(TranscriptSegment(**item))
    except Exception as exc:
        return _error(400, f"Invalid segment: {exc}")

    duration = None
    if project["video_path"] and os.path.isfile(project["video_path"]):
        try:
            duration = await get_video_duration(project["video_path"])
        except Exception:
            pass
    analysis = _build_analysis(segments, duration, "import")
    db.update_project(project_id, analysis=analysis)
    return analysis


@router.put("/{project_id}/analysis/layout")
async def save_layout(project_id: str, layout: list[LayoutRange]):
    """Replace the whole range list: move boundaries, split or merge ranges.

    Ranges must be in order and must not overlap. Segments follow the range
    their middle falls in, and take its language.
    """
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    analysis = project["analysis"]
    if not analysis or analysis.get("status") != "done":
        return _error(409, "Nothing to edit yet — transcribe first")
    if not layout:
        return _error(400, "At least one range is needed")

    limit = float(analysis.get("duration") or 0) or None
    prev_end = 0.0
    for i, r in enumerate(layout):
        if not r.lang.strip():
            return _error(400, "lang cannot be empty")
        if r.start < 0 or (limit and r.end > limit + 0.05):
            return _error(400, "A range is outside the video")
        if r.end - r.start < MIN_LAYOUT_S:
            return _error(400, f"Range {i + 1} is shorter than {MIN_LAYOUT_S} seconds")
        if r.start < prev_end - 1e-6:
            return _error(400, f"Range {i + 1} overlaps the one before it")
        prev_end = r.end

    ranges = [
        {"id": f"r{i}", "lang": r.lang.strip(), "start": round(r.start, 3), "end": round(r.end, 3),
         "segment_ids": [], "selected": r.selected}
        for i, r in enumerate(layout)
    ]
    for seg in analysis["segments"]:
        mid = (seg["start_s"] + seg["end_s"]) / 2
        # The range holding the middle; in a gap, the nearest one.
        home = next((x for x in ranges if x["start"] <= mid < x["end"]), None) or min(
            ranges, key=lambda x: min(abs(mid - x["start"]), abs(mid - x["end"])))
        home["segment_ids"].append(seg["id"])
        seg["lang"] = home["lang"]
    analysis["ranges"] = ranges
    analysis["updated_at"] = _now()
    db.update_project(project_id, analysis=analysis)
    return analysis


@router.put("/{project_id}/analysis/ranges")
async def save_ranges(project_id: str, edits: list[RangeEdit]):
    """Relabel a range's language and/or tick it for dubbing."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    analysis = project["analysis"]
    if not analysis or analysis.get("status") != "done":
        return _error(409, "Nothing to edit yet — transcribe first")

    by_id = {r["id"]: r for r in analysis["ranges"]}
    segs = {s["id"]: s for s in analysis["segments"]}
    for e in edits:
        r = by_id.get(e.id)
        if r is None:
            return _error(404, f"Unknown range '{e.id}'")
        if e.lang is not None:
            lang = e.lang.strip()
            if not lang:
                return _error(400, "lang cannot be empty")
            r["lang"] = lang
            for sid in r["segment_ids"]:
                if sid in segs:
                    segs[sid]["lang"] = lang
        if e.selected is not None:
            r["selected"] = e.selected

    analysis["updated_at"] = _now()
    db.update_project(project_id, analysis=analysis)
    return analysis
