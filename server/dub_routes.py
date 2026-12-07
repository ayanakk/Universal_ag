"""Routes for the saved dubbing steps: translate, dub (speak), preview and export."""

from __future__ import annotations

import os
import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Body
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from server import db
from server.models import OutputType
from server.services import dubsteps
from server.services.pipeline import create_job, get_job, run_pipeline

router = APIRouter(prefix="/api/projects", tags=["dub"])


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _project(project_id: str):
    return db.get_project(project_id)


def _active(project: dict) -> bool:
    job = get_job(project["last_job_id"]) if project.get("last_job_id") else None
    return bool(job and job.status.value not in ("completed", "failed", "cancelled"))


class TranslateBody(BaseModel):
    langs: Optional[list[str]] = None


class SpeakBody(BaseModel):
    langs: Optional[list[str]] = None


class LineEdit(BaseModel):
    text: str


class ExportBody(BaseModel):
    format: str = "video"
    subtitles: bool = True


@router.get("/{project_id}/dub")
async def get_dub(project_id: str):
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    return dubsteps.view(project)


@router.post("/{project_id}/dub/translate")
async def translate_step(project_id: str, background_tasks: BackgroundTasks,
                         body: Optional[TranslateBody] = Body(default=None)):
    """Step 1 (voice clone method): translate the ticked transcript lines. Costs next to nothing."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    if project["dubbing_model"] != "tts":
        return _error(400, "Translate is a separate step only for the voice clone method")
    if dubsteps.get_state(project_id).get("status") == "translating":
        return _error(409, "Translation is already running")
    langs = [l for l in ((body.langs if body and body.langs else None) or project["target_langs"])
             if l != project["source_lang"]]
    if not langs:
        return _error(400, "Pick a target language different from the source")
    background_tasks.add_task(dubsteps.run_translate, project_id, langs, project["tts_model"])
    return {"status": "translating"}


@router.put("/{project_id}/dub/{lang}/lines/{line_id}")
async def edit_line(project_id: str, lang: str, line_id: str, body: LineEdit):
    """Change a translated line. Its old voice stays until it is regenerated."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    ls = dubsteps.get_state(project_id).get("langs", {}).get(lang)
    if not ls or not any(l["id"] == line_id for l in ls["lines"]):
        return _error(404, "Line not found")
    if ls.get("model") != "tts":
        return _error(400, "Only voice clone dubs can be edited line by line")
    dubsteps.set_line(project_id, lang, line_id, text=body.text.strip())
    return dubsteps.view(project)["langs"][lang]


def _start_speak(project: dict, background_tasks: BackgroundTasks, langs: list[str],
                 line_ids: Optional[list[str]], auto_approve: bool):
    if not project["voice_consent"]:
        return _error(400, "Confirm you have the right to clone this voice first")
    if _active(project):
        return _error(409, "A dubbing job is already running for this project")
    state = dubsteps.get_state(project["id"])
    langs = [l for l in langs if state.get("langs", {}).get(l, {}).get("model") == "tts"]
    if not langs:
        return _error(400, "Translate first: there is nothing to speak yet")
    job_id = str(uuid.uuid4())
    job = create_job(
        job_id, project["video_path"], source_lang=project["source_lang"], target_langs=langs,
        subtitles=project["subtitles"], output_type=OutputType(project["output_type"]),
        app_project_id=project["id"], dubbing_model="tts", tts_model=project["tts_model"],
        step="speak", line_ids=line_ids, auto_approve=auto_approve,
    )
    db.update_project(project["id"], last_job_id=job_id)
    background_tasks.add_task(run_pipeline, job_id)
    return {"job_id": job.id, "status": job.status.value}


@router.post("/{project_id}/dub/speak")
async def speak_step(project_id: str, background_tasks: BackgroundTasks,
                     body: Optional[SpeakBody] = Body(default=None)):
    """Step 2: clone the voice and speak every line that has no current voice (asks for approval)."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    langs = (body.langs if body and body.langs else None) or project["target_langs"]
    return _start_speak(project, background_tasks, langs, None, False)


@router.post("/{project_id}/dub/{lang}/lines/{line_id}/regenerate")
async def regenerate_line(project_id: str, lang: str, line_id: str, background_tasks: BackgroundTasks):
    """Speak one line again (after editing its text): pays only for that line, no approval pause."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    return _start_speak(project, background_tasks, [lang], [line_id], True)


@router.get("/{project_id}/dub/{lang}/lines/{line_id}/audio")
async def line_audio(project_id: str, lang: str, line_id: str):
    ls = dubsteps.get_state(project_id).get("langs", {}).get(lang, {})
    for l in ls.get("lines", []):
        if l["id"] == line_id and l.get("audio") and os.path.isfile(l["audio"]):
            return FileResponse(l["audio"], media_type="audio/wav")
    return _error(404, "No audio for this line yet")


@router.get("/{project_id}/dub/{lang}/preview.wav")
async def preview(project_id: str, lang: str):
    """The dubbed audio for this language on the video's timeline, to play next to the video."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    try:
        path = await dubsteps.build_track(
            project, lang, os.path.join(dubsteps.lang_dir(project_id, lang), "preview.wav"))
    except Exception as exc:
        return _error(400, str(exc))
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/dub/{lang}/export")
async def export_step(project_id: str, lang: str, body: Optional[ExportBody] = Body(default=None)):
    """Step 3: put the dub into the video (or write audio only), check the file, write subtitles."""
    project = _project(project_id)
    if not project:
        return _error(404, "Project not found")
    body = body or ExportBody()
    if not (project["video_path"] and os.path.isfile(project["video_path"])):
        return _error(400, "The project's video is missing")
    try:
        files = await dubsteps.export(project, lang, body.format, body.subtitles)
    except Exception as exc:
        return _error(400, str(exc))
    return {"files": sorted(files)}


@router.get("/{project_id}/dub/{lang}/export/{kind}")
async def download_export(project_id: str, lang: str, kind: str):
    files = dubsteps.get_state(project_id).get("langs", {}).get(lang, {}).get("exports", {})
    path = files.get(kind)
    if kind not in ("video", "audio", "srt", "vtt") or not path or not os.path.isfile(path):
        return _error(404, "Nothing exported yet")
    return FileResponse(path, filename=os.path.basename(path))


@router.delete("/{project_id}/dub/{lang}")
async def discard(project_id: str, lang: str):
    """Forget this language's translation and dub (the files stay on disk until the project is deleted)."""
    if not _project(project_id):
        return _error(404, "Project not found")
    dubsteps.mutate(project_id, lambda st: st["langs"].pop(lang, None))
    return {"ok": True}
