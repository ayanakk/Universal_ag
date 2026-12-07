"""Project routes — create a project, attach its one video, start dubbing."""

from __future__ import annotations

import os
import shutil
import uuid
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, File, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from server import db, paths
from server.models import (
    ConvertResponse,
    OutputType,
    ProjectCreate,
    ProjectResponse,
    ProjectUpdate,
)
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
    )
    return _to_response(updated)  # type: ignore[arg-type]


@router.get("/{project_id}/video")
async def stream_video(project_id: str):
    project = db.get_project(project_id)
    if not project or not project["video_path"] or not os.path.isfile(project["video_path"]):
        return _error(404, "Video not found")
    return FileResponse(project["video_path"], filename=project["video_filename"])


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

    job_id = str(uuid.uuid4())
    job = create_job(
        job_id,
        project["video_path"],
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
