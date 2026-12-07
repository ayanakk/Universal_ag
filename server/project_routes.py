"""Project routes — create a project, attach its one video, start dubbing."""

from __future__ import annotations

import os
import shutil
import uuid
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Body, BackgroundTasks, File, UploadFile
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
from server.services import langdetect, whisper_stt
from server.services.ffmpeg_utils import extract_audio_wav, get_video_duration
from server.routes import MAX_TARGET_LANGS
from server.services.pipeline import create_job, get_job, run_pipeline

router = APIRouter(prefix="/api/projects")

ALLOWED_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
_TERMINAL = ("completed", "failed", "cancelled")


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _to_response(p: dict[str, Any]) -> ProjectResponse:
    has_video = bool(p["video_path"] and os.path.isfile(p["video_path"]))
    return ProjectResponse(
        **{k: p[k] for k in (
            "id", "name", "description", "source_lang", "target_langs", "subtitles",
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
    for required in ("name", "source_lang", "target_langs", "subtitles", "output_type"):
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


@router.post("/{project_id}/video", response_model=ProjectResponse)
async def upload_video(project_id: str, video: UploadFile = File(...)):
    """Attach the project's video, replacing any earlier one."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    if _job_is_active(project["last_job_id"]):
        return _error(409, "A dubbing job is still running; cancel it first")

    ext = os.path.splitext(video.filename or "")[1].lower()
    if ext not in ALLOWED_EXTS:
        return _error(400, "Only video files are allowed (mp4, mov, avi, mkv, webm)")

    pdir = paths.project_dir(project_id)
    os.makedirs(pdir, exist_ok=True)
    dest = os.path.join(pdir, f"source{ext}")
    # Write beside the target and swap in, so a failed upload keeps the old video.
    tmp = os.path.join(pdir, f".upload-{uuid.uuid4().hex}{ext}")
    try:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(video.file, f)
        old = project["video_path"]
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if old and old != dest and os.path.isfile(old):
        os.remove(old)

    updated = db.update_project(
        project_id,
        video_filename=os.path.basename(video.filename or f"source{ext}"),
        video_path=dest,
        video_size=os.path.getsize(dest),
        source_url=None,
        analysis=None,  # a transcript of the old video no longer applies
    )
    return _to_response(updated)  # type: ignore[arg-type]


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


@router.post("/{project_id}/convert", response_model=ConvertResponse)
async def convert_project(project_id: str, background_tasks: BackgroundTasks):
    """Start dubbing the project's saved video with the project's settings."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    if not (project["video_path"] and os.path.isfile(project["video_path"])):
        return _error(400, "Add a video to this project first")
    if _job_is_active(project["last_job_id"]):
        return _error(409, "A dubbing job is already running for this project")

    dub_ranges = _selected_ranges(project["analysis"])
    if dub_ranges == []:
        return _error(400, "Tick at least one language range to dub")

    job_id = str(uuid.uuid4())
    job = create_job(
        job_id,
        project["video_path"],
        dub_ranges=dub_ranges,
        source_lang=project["source_lang"],
        target_langs=project["target_langs"],
        start_time=project["start_time"],
        end_time=project["end_time"],
        subtitles=project["subtitles"],
        output_type=OutputType(project["output_type"]),
        app_project_id=project_id,
    )
    db.update_project(project_id, last_job_id=job_id)
    background_tasks.add_task(run_pipeline, job_id)
    return ConvertResponse(
        job_id=job.id,
        status=job.status.value,
        message=f"Dubbing into {len(job.target_langs)} language(s)",
    )


# ---------------------------------------------------------------------------
# Transcription and the language timeline
# ---------------------------------------------------------------------------


class RangeEdit(BaseModel):
    id: str
    lang: Optional[str] = None
    selected: Optional[bool] = None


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


async def _run_transcribe(project_id: str) -> None:
    """Background task: audio -> Whisper -> labelled segments -> saved ranges."""
    wav = os.path.join(paths.project_dir(project_id), "audio_16k.wav")
    try:
        project = db.get_project(project_id)
        if not project or not project["video_path"]:
            raise RuntimeError("Project has no video")
        duration = await get_video_duration(project["video_path"])
        await extract_audio_wav(project["video_path"], wav)
        segments = await whisper_stt.transcribe(wav)
        analysis = _build_analysis(segments, duration, "whisper")
    except Exception as exc:
        print(f"[{project_id}] Transcription failed: {exc!r}")
        analysis = {"status": "failed", "error": str(exc) or repr(exc), "updated_at": _now()}
    finally:
        if os.path.exists(wav):
            os.remove(wav)
    if db.get_project(project_id):  # the project may have been deleted meanwhile
        db.update_project(project_id, analysis=analysis)


@router.post("/{project_id}/transcribe")
async def transcribe_project(project_id: str, background_tasks: BackgroundTasks):
    """Transcribe the saved video locally (no ElevenLabs credits)."""
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    if not (project["video_path"] and os.path.isfile(project["video_path"])):
        return _error(400, "Add a video to this project first")
    if (project["analysis"] or {}).get("status") == "running":
        return _error(409, "Transcription is already running")

    db.update_project(
        project_id, analysis={"status": "running", "error": None, "updated_at": _now()}
    )
    background_tasks.add_task(_run_transcribe, project_id)
    return {"status": "running"}


@router.get("/{project_id}/analysis")
async def get_analysis(project_id: str):
    project = db.get_project(project_id)
    if not project:
        return _error(404, "Project not found")
    return project["analysis"] or {"status": "none"}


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
