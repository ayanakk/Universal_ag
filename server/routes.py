"""FastAPI routes — file upload, URL download, status polling, and download.

Downloads come in three shapes: one dubbed video, one subtitle track, or the
whole batch zipped together.
"""

from __future__ import annotations

import os
import shutil
import uuid
import zipfile

from fastapi import APIRouter, BackgroundTasks, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from typing import Optional

from server import db, paths
from server.models import (
    AUTO_DETECT,
    ConvertResponse,
    ConvertUrlRequest,
    JobStatus,
    JobStatusResponse,
    LanguageStatusResponse,
    OutputType,
)
from server.services.dubbing import write_srt, write_vtt
from server.services.pipeline import (
    approve_job,
    cancel_job_approval,
    create_job,
    get_job,
    job_work_dir,
    persist_job,
    run_pipeline,
)

router = APIRouter(prefix="/api")

# A batch beyond this is almost always a mis-click, and every language is
# billed separately.
MAX_TARGET_LANGS = 8


def _parse_time(value: Optional[str], field: str) -> Optional[float]:
    """Parse an optional seconds value from a form field."""
    if value is None or value.strip() == "":
        return None
    try:
        seconds = float(value)
    except ValueError:
        raise ValueError(f"{field} must be a number of seconds")
    if seconds < 0:
        raise ValueError(f"{field} must be a non-negative number of seconds")
    return seconds


def _parse_bool(value: Optional[str]) -> Optional[bool]:
    """Read a checkbox-style form field. Absent or blank means 'not stated'."""
    if value is None or value.strip() == "":
        return None
    return value.strip().lower() not in ("0", "false", "no", "off")


def _parse_langs(raw: Optional[str]) -> Optional[list[str]]:
    """Parse the comma-separated target list sent by the multipart form."""
    if not raw or not raw.strip():
        return None
    return [part.strip() for part in raw.split(",") if part.strip()]


def _validate_langs(langs: Optional[list[str]]) -> Optional[str]:
    """Return an error message if the requested batch is unusable."""
    if langs is None:
        return None
    unique = list(dict.fromkeys(langs))
    if not unique:
        return "Select at least one target language"
    if len(unique) > MAX_TARGET_LANGS:
        return f"At most {MAX_TARGET_LANGS} target languages per job"
    return None


# ---------------------------------------------------------------------------
# POST /api/convert — file upload
# ---------------------------------------------------------------------------


@router.post("/convert", response_model=ConvertResponse)
async def convert_upload(
    background_tasks: BackgroundTasks,
    video: UploadFile = File(...),
    sourceLang: Optional[str] = Form(None),
    targetLangs: Optional[str] = Form(None),
    targetLang: Optional[str] = Form(None),
    startTime: Optional[str] = Form(None),
    endTime: Optional[str] = Form(None),
    subtitles: Optional[str] = Form(None),
    outputType: Optional[str] = Form(None),
):
    """Accept a video file upload and start the dubbing pipeline."""
    # Validate file extension
    allowed = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
    ext = os.path.splitext(video.filename or "")[1].lower()
    if ext not in allowed:
        return JSONResponse(
            status_code=400,
            content={"error": "Only video files are allowed (mp4, mov, avi, mkv, webm)"},
        )

    # Target languages — the plural field wins, the singular one is legacy.
    langs = _parse_langs(targetLangs) or _parse_langs(targetLang)
    lang_error = _validate_langs(langs)
    if lang_error:
        return JSONResponse(status_code=400, content={"error": lang_error})

    # Parse time range
    try:
        start_time = _parse_time(startTime, "startTime")
        end_time = _parse_time(endTime, "endTime")
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})

    if start_time is not None and end_time is not None and end_time <= start_time:
        return JSONResponse(
            status_code=400,
            content={"error": "endTime must be greater than startTime"},
        )

    # Every job belongs to a project; this legacy route makes one on the fly.
    project = db.create_project(
        os.path.splitext(video.filename or "Untitled")[0] or "Untitled",
        source_lang=sourceLang,
        target_langs=langs,
        start_time=start_time,
        end_time=end_time,
    )
    os.makedirs(paths.project_dir(project["id"]), exist_ok=True)
    dest_path = os.path.join(paths.project_dir(project["id"]), f"source{ext}")

    with open(dest_path, "wb") as f:
        shutil.copyfileobj(video.file, f)
    db.update_project(
        project["id"],
        video_filename=video.filename,
        video_path=dest_path,
        video_size=os.path.getsize(dest_path),
    )

    # Create job and start pipeline in the background
    job_id = str(uuid.uuid4())
    job = create_job(
        job_id,
        dest_path,
        source_lang=sourceLang,
        target_langs=langs,
        start_time=start_time,
        end_time=end_time,
        subtitles=_parse_bool(subtitles),
        output_type=OutputType(outputType) if outputType in ("audio", "video") else None,
        app_project_id=project["id"],
    )
    db.update_project(project["id"], last_job_id=job_id)

    background_tasks.add_task(run_pipeline, job_id)

    return ConvertResponse(
        job_id=job.id,
        status=job.status.value,
        message=f"Dubbing into {len(job.target_langs)} language(s)",
    )


# ---------------------------------------------------------------------------
# POST /api/convert-url — download from URL
# ---------------------------------------------------------------------------


@router.post("/convert-url", response_model=ConvertResponse)
async def convert_url(
    body: ConvertUrlRequest,
    background_tasks: BackgroundTasks,
):
    """Accept a video URL and start the dubbing pipeline.

    The video will be downloaded from the URL (via yt-dlp) before dubbing.
    """
    if not body.url or not body.url.strip():
        return JSONResponse(status_code=400, content={"error": "URL is required"})

    langs = body.resolved_targets()
    lang_error = _validate_langs(langs)
    if lang_error:
        return JSONResponse(status_code=400, content={"error": lang_error})

    if (
        body.start_time is not None
        and body.end_time is not None
        and body.end_time <= body.start_time
    ):
        return JSONResponse(
            status_code=400,
            content={"error": "endTime must be greater than startTime"},
        )

    project = db.create_project(
        body.url.strip()[:80],
        source_lang=body.source_lang,
        target_langs=langs,
        start_time=body.start_time,
        end_time=body.end_time,
        source_url=body.url.strip(),
    )
    job_id = str(uuid.uuid4())
    job = create_job(
        job_id,
        "",  # video_path will be set after download
        source_lang=body.source_lang,
        target_langs=langs,
        start_time=body.start_time,
        end_time=body.end_time,
        source_url=body.url.strip(),
        subtitles=body.subtitles,
        output_type=body.output_type,
        app_project_id=project["id"],
    )
    db.update_project(project["id"], last_job_id=job_id)

    background_tasks.add_task(run_pipeline, job_id)

    return ConvertResponse(
        job_id=job.id,
        status=job.status.value,
        message="Conversion started — downloading video from URL",
    )


# ---------------------------------------------------------------------------
# GET /api/status/:jobId
# ---------------------------------------------------------------------------


@router.get("/status/{job_id}", response_model=JobStatusResponse)
async def job_status(job_id: str):
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    languages = [
        LanguageStatusResponse(
            lang=o.lang,
            status=o.status.value,
            progress=round(o.progress * 100),
            has_output=bool(o.output_path and os.path.isfile(o.output_path)),
            has_subtitles=bool(o.srt_path and os.path.isfile(o.srt_path)),
            error=o.error,
        )
        for o in job.outputs
    ]

    return JobStatusResponse(
        id=job.id,
        status=job.status.value,
        progress=job.progress,
        error=job.error,
        has_output=bool(job.completed_outputs()),
        languages=languages,
        completed_count=len(job.completed_outputs()),
        total_count=len(job.outputs),
        estimated_credits=job.estimated_credits,
        estimated_usd=job.estimated_usd,
        characters=job.characters,
        dubbing_model=job.dubbing_model,
        credits_remaining=job.credits_remaining,
    )


# ---------------------------------------------------------------------------
# GET /api/download/:jobId — one dubbed video
# ---------------------------------------------------------------------------


@router.get("/download/{job_id}")
async def download_result(job_id: str, lang: Optional[str] = None):
    """Download one dubbed video. Without ``lang``, the first completed one."""
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    done = job.completed_outputs()
    if not done:
        return JSONResponse(
            status_code=400, content={"error": "Video not ready for download"}
        )

    if lang:
        out = job.output_for(lang)
        if not out or not out.output_path:
            return JSONResponse(
                status_code=404,
                content={"error": f"No completed dub for language '{lang}'"},
            )
    else:
        out = done[0]

    path = out.output_path
    from server.models import OutputType as _OT
    if job.output_type == _OT.AUDIO:
        name = f"translated_audio.{out.lang}.mp3"
        media_type = "audio/mpeg"
    else:
        name = f"translated_video.{out.lang}.mp4"
        media_type = "video/mp4"

    if not os.path.isfile(path):
        return JSONResponse(status_code=404, content={"error": "Output file not found"})

    return FileResponse(path, filename=name, media_type=media_type)


# ---------------------------------------------------------------------------
# GET /api/subtitles/:jobId — SRT / VTT, translated or original
# ---------------------------------------------------------------------------


@router.get("/subtitles/{job_id}")
async def download_subtitles(
    job_id: str,
    lang: Optional[str] = None,
    format: str = "srt",
    track: str = "target",
):
    """Serve a subtitle file for a job.

    ``track=source`` returns the original-language subtitles, which came free
    with the dubbing transcript.
    """
    fmt = format.lower()
    if fmt not in ("srt", "vtt"):
        return JSONResponse(
            status_code=400, content={"error": "format must be 'srt' or 'vtt'"}
        )

    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    if not job.subtitles:
        return JSONResponse(
            status_code=404,
            content={"error": "This job was run without subtitles"},
        )

    out = job.output_for(lang) if lang else next(
        (o for o in job.outputs if o.segments), None
    )
    if not out or not out.segments:
        return JSONResponse(
            status_code=404, content={"error": "No subtitles available for this job"}
        )

    is_source = track == "source"
    label = job.source_label if is_source else out.lang
    writer = write_vtt if fmt == "vtt" else write_srt

    # Render on demand rather than trusting a file that the best-effort
    # transcript step may never have written.
    work_dir = job_work_dir(job)
    os.makedirs(work_dir, exist_ok=True)
    tmp_path = os.path.join(work_dir, f"_serve.{label}.{track}.{fmt}")
    writer(out.segments, tmp_path, track="source" if is_source else "target")

    with open(tmp_path, "r", encoding="utf-8") as f:
        content = f.read()

    media = "text/vtt" if fmt == "vtt" else "application/x-subrip"
    return Response(
        content=content,
        media_type=f"{media}; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="subtitles.{label}.{fmt}"'
            )
        },
    )


# ---------------------------------------------------------------------------
# GET /api/download-all/:jobId — every language, zipped
# ---------------------------------------------------------------------------


@router.get("/download-all/{job_id}")
async def download_bundle(job_id: str, subtitles: Optional[bool] = None):
    """Zip every completed dub — video plus subtitle tracks — into one file.

    ``subtitles`` defaults to whatever the job was started with; passing it
    explicitly can still drop the tracks from an otherwise subtitled job.

    Stored, not deflated: MP4 is already compressed, so deflating costs CPU
    and saves close to nothing on a multi-hundred-megabyte batch.
    """
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    want_subs = job.subtitles if subtitles is None else (subtitles and job.subtitles)

    done = job.completed_outputs()
    if not done:
        return JSONResponse(
            status_code=400, content={"error": "No completed dubs to bundle"}
        )

    work_dir = job_work_dir(job)
    os.makedirs(work_dir, exist_ok=True)
    # The subtitle choice is part of the zip's identity — a cached bundle built
    # the other way round must not be served back.
    suffix = "" if want_subs else "_nosubs"
    bundle_path = os.path.join(work_dir, f"dubs_{job_id[:8]}{suffix}.zip")

    # Rebuild whenever a new language has landed since the last bundle.
    stale = (
        not os.path.isfile(bundle_path)
        or job.bundle_path != bundle_path
        or _bundle_is_stale(bundle_path, done)
    )

    if stale:
        from server.models import OutputType as _OT
        with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_STORED) as zf:
            for out in done:
                if os.path.isfile(out.output_path):
                    if job.output_type == _OT.AUDIO:
                        zf.write(out.output_path, f"{out.lang}/audio.{out.lang}.mp3")
                    else:
                        zf.write(out.output_path, f"{out.lang}/video.{out.lang}.mp4")
                if not want_subs:
                    continue
                for path, arc in (
                    (out.srt_path, f"{out.lang}/subtitles.{out.lang}.srt"),
                    (out.vtt_path, f"{out.lang}/subtitles.{out.lang}.vtt"),
                ):
                    if path and os.path.isfile(path):
                        zf.write(path, arc)

            if want_subs and job.source_srt_path and os.path.isfile(job.source_srt_path):
                zf.write(
                    job.source_srt_path,
                    f"original/subtitles.{job.source_label}.srt",
                )

            zf.writestr("README.txt", _bundle_readme(job, done, want_subs))

        job.bundle_path = bundle_path

    return FileResponse(
        bundle_path,
        filename=f"dubs_{job_id[:8]}.zip",
        media_type="application/zip",
    )


def _bundle_is_stale(bundle_path: str, done: list) -> bool:
    """True if any delivered video is newer than the zip on disk."""
    try:
        built = os.path.getmtime(bundle_path)
    except OSError:
        return True
    return any(
        os.path.isfile(o.output_path) and os.path.getmtime(o.output_path) > built
        for o in done
    )


def _bundle_readme(job, done: list, want_subs: bool) -> str:
    lines = [
        "Dubbed with ElevenLabs — one source transcription, several languages.",
        "",
        f"Job:            {job.id}",
        f"Source language: "
        + ("auto-detected" if job.source_lang == AUTO_DETECT else job.source_lang),
        f"Delivered:       {len(done)} of {len(job.outputs)} requested",
        "",
        "Contents:",
    ]
    for out in done:
        lines.append(
            f"  {out.lang}/  video"
            + (" + .srt + .vtt subtitles" if want_subs else "")
        )
    if want_subs and job.source_srt_path:
        lines.append(f"  original/  {job.source_lang} subtitles from the source audio")

    failed = [o for o in job.outputs if o.status.value == "failed"]
    if failed:
        lines += ["", "Not delivered:"]
        lines += [f"  {o.lang}: {o.error}" for o in failed]
    return "\n".join(lines) + "\n"


@router.post("/cancel/{job_id}")
async def cancel_job(job_id: str):
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    # If pipeline is paused at approval, unblock it so it exits cleanly.
    cancel_job_approval(job_id)

    job.status = JobStatus.CANCELLED
    job.error = "Workflow cancelled by user"
    persist_job(job)
    return {"message": "Job cancelled"}


@router.post("/approve/{job_id}")
async def approve_job_route(job_id: str):
    """Approve the credit spend and resume the pipeline."""
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})
    approve_job(job_id)
    return {"ok": True}


@router.get("/transcript/{job_id}")
async def get_transcript(job_id: str, lang: Optional[str] = None):
    job = get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    out = job.output_for(lang) if lang else next(
        (o for o in job.outputs if o.segments), None
    )
    segments = out.segments if out else job.transcript_segments
    return {
        "lang": out.lang if out else None,
        "segments": [s.model_dump() for s in segments],
    }


# ---------------------------------------------------------------------------
# POST /api/cleanup — remove old job files
# ---------------------------------------------------------------------------


@router.post("/cleanup")
async def cleanup_old_jobs():
    """Remove uploaded files and output directories for terminal jobs.

    Cleans up disk space by deleting files for jobs that are
    completed, failed, or cancelled.
    """
    from server.services.pipeline import _jobs
    import time

    cleaned = 0
    one_hour_ago = time.time() - 3600

    output_dir = paths.OUTPUT_DIR

    for job_id, job in list(_jobs.items()):
        # Project jobs are durable: their files belong to the project.
        if job.app_project_id:
            continue
        if job.status.value not in ("completed", "failed", "cancelled"):
            continue
        if job.created_at.timestamp() > one_hour_ago:
            continue

        # Remove output directory
        job_output = os.path.join(output_dir, job_id)
        if os.path.isdir(job_output):
            shutil.rmtree(job_output, ignore_errors=True)

        # Remove uploaded file
        if job.video_path and os.path.isfile(job.video_path):
            try:
                os.remove(job.video_path)
            except OSError:
                pass

        del _jobs[job_id]
        cleaned += 1

    return {"message": f"Cleaned up {cleaned} old jobs"}
