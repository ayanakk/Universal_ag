"""Saved dubbing steps: translate -> dub -> export, kept per project so any step can be redone.

The project's ``dub`` column holds, per target language, the translated lines (and, once
dubbed, the spoken audio of each line or the finished dubbed track). Nothing here talks to
ElevenLabs; ``pipeline.py`` runs the paid speaking step and writes its results back through
``set_line``/``save_lang``.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from typing import Any, Callable, Optional

from server import db, paths
from server.models import TranscriptSegment
from server.services import translate as translator
from server.services import tts_dub
from server.services.ffmpeg_utils import (
    convert_audio_to_mp3,
    get_video_duration,
    merge_video_with_audio,
    place_clips,
    trim_video,
    verify_output,
)
from server.services.dubbing import write_srt, write_vtt
from server.services import ranges as rng


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def lang_dir(project_id: str, lang: str) -> str:
    d = os.path.join(paths.project_dir(project_id), "dub", lang)
    os.makedirs(d, exist_ok=True)
    return d


# ---- state ----------------------------------------------------------------------

def get_state(project_id: str) -> dict[str, Any]:
    p = db.get_project(project_id) or {}
    return p.get("dub") or {"status": "idle", "error": None, "langs": {}}


def mutate(project_id: str, fn: Callable[[dict], None]) -> dict[str, Any]:
    """Read, change and save the dub state in one synchronous step (no awaits: no races)."""
    state = get_state(project_id)
    state.setdefault("langs", {})
    fn(state)
    state["updated_at"] = now()
    db.update_project(project_id, dub=state)
    return state


def set_line(project_id: str, lang: str, line_id: str, **changes: Any) -> None:
    def f(state):
        for ln in state["langs"].get(lang, {}).get("lines", []):
            if ln["id"] == line_id:
                ln.update(changes)
    mutate(project_id, f)


def line_status(ln: dict) -> str:
    """What the timeline shows for a line: text (not spoken yet), ready, edited, too_long, failed."""
    if ln.get("status") == "failed":
        return "failed"
    if not ln.get("audio") or not os.path.isfile(ln["audio"]):
        return "text"
    if (ln.get("text") or "") != (ln.get("text_at_speak") or ""):
        return "edited"
    return "too_long" if ln.get("status") == "too_long" else "ready"


def selected_ranges(analysis: Optional[dict]) -> Optional[list[tuple[float, float]]]:
    """Ticked ranges as (start, end), or None when everything is ticked / no timeline."""
    if not analysis or analysis.get("status") != "done" or not analysis.get("ranges"):
        return None
    allr = analysis["ranges"]
    chosen = [(r["start"], r["end"]) for r in allr if r.get("selected", True)]
    return None if len(chosen) == len(allr) else chosen


def source_lines(project: dict) -> tuple[list[TranscriptSegment], Optional[list[tuple[float, float]]], str]:
    """The transcript lines (with words) inside the ticked ranges, those ranges, and a
    fingerprint of both that changes whenever the source side changes."""
    analysis = project.get("analysis") or {}
    segs = [TranscriptSegment(**s) for s in analysis.get("segments", [])]
    ranges = selected_ranges(analysis)
    lines = tts_dub.plan_segments(segs, ranges)
    key = hashlib.sha1(json.dumps(
        [[l.id, round(l.start_s, 3), round(l.end_s, 3), l.source_text] for l in lines] + [ranges]
    ).encode()).hexdigest()[:16]
    return lines, ranges, key


def view(project: dict) -> dict[str, Any]:
    """The state as the frontend sees it: statuses computed, file paths left out, stale flagged."""
    state = get_state(project["id"])
    _lines, _ranges, key = source_lines(project)
    langs = {}
    for lang, ls in state.get("langs", {}).items():
        lines = [
            {k: v for k, v in ln.items() if k not in ("audio", "text_at_speak")}
            | {"status": line_status(ln) if ls.get("model") == "tts" else "ready"}
            for ln in ls.get("lines", [])
        ]
        langs[lang] = {
            "stage": ls.get("stage"), "model": ls.get("model"), "tts_model": ls.get("tts_model"),
            "stale": ls.get("source_key") != key and ls.get("model") == "tts",
            "lines": lines, "has_track": bool(ls.get("track") and os.path.isfile(ls["track"])),
            "exports": ls.get("exports", {}), "updated_at": ls.get("updated_at"),
            "characters": sum(len(l["text"] or "") for l in ls.get("lines", [])),
        }
    return {"status": state.get("status", "idle"), "error": state.get("error"), "langs": langs}


# ---- step 1: translate ------------------------------------------------------------

async def translate_lines(
    segs: list[TranscriptSegment], source_lang: str, target: str
) -> list[str]:
    """Translate each line into ``target`` (lines already in that language are kept)."""
    texts = [""] * len(segs)
    groups: dict[Optional[str], list[int]] = {}
    for i, sg in enumerate(segs):
        src = sg.lang or (None if source_lang in ("auto", "") else source_lang)
        groups.setdefault(src, []).append(i)
    for src, idxs in groups.items():
        base = [(segs[i].source_text or "").strip() for i in idxs]
        if src == target:
            got = base
        else:
            got = await translator.translate(base, src, target)
        for i, t in zip(idxs, got):
            texts[i] = t.strip()
    return texts


async def run_translate(project_id: str, langs: list[str], tts_model: str) -> None:
    """Translate the ticked lines into each language, keeping lines that are already done."""
    def start(state):
        state["status"], state["error"] = "translating", None
    mutate(project_id, start)
    try:
        project = db.get_project(project_id)
        segs, ranges, key = source_lines(project)
        if not segs:
            raise RuntimeError(
                "There is no transcript text inside the ticked parts. Make the transcript with "
                "ElevenLabs Scribe (or Whisper medium) so it has words, then try again.")
        for lang in langs:
            old = {l["id"]: l for l in get_state(project_id).get("langs", {}).get(lang, {}).get("lines", [])}
            todo = [s for s in segs if not (s.id in old and old[s.id].get("source_text") == s.source_text)]
            fresh = dict(zip([s.id for s in todo], await translate_lines(todo, project["source_lang"], lang)))
            lines = []
            for s in segs:
                if s.id in fresh:
                    lines.append({"id": s.id, "start": s.start_s, "end": s.end_s, "source_text": s.source_text,
                                  "lang": s.lang, "text": fresh[s.id], "audio": None, "audio_dur": None,
                                  "tempo": 1.0, "text_at_speak": None, "status": "text"})
                else:  # unchanged source: keep the (possibly hand-edited) text and its audio
                    lines.append(old[s.id] | {"start": s.start_s, "end": s.end_s})

            def save(state, lang=lang, lines=lines):
                prev = state["langs"].get(lang, {})
                state["langs"][lang] = {
                    "stage": prev.get("stage", "translated") if prev.get("stage") == "dubbed" else "translated",
                    "model": "tts", "tts_model": tts_model, "source_key": key, "ranges": ranges,
                    "lines": lines, "track": None, "exports": prev.get("exports", {}),
                    "updated_at": now(),
                }
            mutate(project_id, save)
        mutate(project_id, lambda st: st.update(status="idle"))
    except Exception as exc:
        mutate(project_id, lambda st: st.update(status="failed", error=str(exc) or repr(exc)))


def keep_track(project_id: str, lang: str, audio_path: str, lines: list[dict], model: str) -> str:
    """Save a provider-dubbed (v1/v2) audio track and its lines as this language's checkpoint."""
    import shutil

    dest = os.path.join(lang_dir(project_id, lang), "track.wav")
    if os.path.abspath(audio_path) != os.path.abspath(dest):
        shutil.copyfile(audio_path, dest)

    def save(state):
        prev = state["langs"].get(lang, {})
        state["langs"][lang] = {"stage": "dubbed", "model": model, "lines": lines, "track": dest,
                                "source_key": None, "ranges": None, "exports": prev.get("exports", {}),
                                "updated_at": now()}
    mutate(project_id, save)
    return dest


# ---- step 3: preview and export -------------------------------------------------

def _section(project: dict) -> tuple[float, Optional[float]]:
    return (project.get("start_time") or 0.0), project.get("end_time")


async def build_track(project: dict, lang: str, out_path: str) -> str:
    """The dubbed audio for ``lang`` on the (trimmed) video's timeline, as a WAV."""
    ls = get_state(project["id"]).get("langs", {}).get(lang)
    if not ls:
        raise RuntimeError("Nothing has been dubbed for this language yet")
    base = project["video_path"]
    start, end = _section(project)
    if ls["model"] != "tts":
        if not (ls.get("track") and os.path.isfile(ls["track"])):
            raise RuntimeError("The dubbed audio is missing; dub this language again")
        return ls["track"]
    spoken = [l for l in ls["lines"] if line_status(l) in ("ready", "too_long", "edited")]
    if not spoken:
        raise RuntimeError("No line has been spoken yet. Run the Dub step first")
    total = await get_video_duration(base)
    sec_len = (min(end, total) if end else total) - start
    base_for_audio = base
    if start or end:
        base_for_audio = await trim_video(base, os.path.join(paths.project_dir(project["id"]), "dub"), start, end)
    ranges = ls.get("ranges")
    if ranges is None:  # everything was ticked: the cloned voice replaces all of the original audio
        mute = [(0.0, sec_len)]
    else:
        mute = rng.usable(rng.clip_to_section([tuple(r) for r in ranges], start or None, end), sec_len)
    clips = [(l["start"] - start, l["audio"]) for l in spoken
             if l["start"] >= start and (end is None or l["start"] < end)]
    return await place_clips(base_for_audio, sorted(clips), mute, out_path)


async def export(project: dict, lang: str, fmt: str, subtitles: bool) -> dict[str, str]:
    """Mix the dub into the video (or write audio only), check the file, write subtitles."""
    if fmt not in ("video", "audio"):
        raise RuntimeError("Export format must be video or audio")
    d = lang_dir(project["id"], lang)
    track = await build_track(project, lang, os.path.join(d, "track.wav"))
    start, end = _section(project)
    base = project["video_path"]
    if start or end:
        base = await trim_video(base, os.path.join(paths.project_dir(project["id"]), "dub"), start, end)
    expect = await get_video_duration(base)
    files: dict[str, str] = {}
    if fmt == "video":
        out = os.path.join(d, f"translated_video.{lang}.mp4")
        await merge_video_with_audio(base, track, out)
        await verify_output(out, expect, video=True)
    else:
        out = os.path.join(d, f"translated_audio.{lang}.mp3")
        await convert_audio_to_mp3(track, out)
        await verify_output(out, expect, video=False)
    files[fmt] = out
    if subtitles:
        ls = get_state(project["id"])["langs"][lang]
        segs = [TranscriptSegment(id=l["id"], start_s=l["start"] - start, end_s=l["end"] - start,
                                  source_text=l["source_text"], translation=l["text"])
                for l in ls["lines"] if l["start"] >= start and (end is None or l["start"] < end)]
        files["srt"] = write_srt(segs, os.path.join(d, f"subtitles.{lang}.srt"))
        files["vtt"] = write_vtt(segs, os.path.join(d, f"subtitles.{lang}.vtt"))

    def save(state):
        state["langs"][lang].setdefault("exports", {}).update(files)
    mutate(project["id"], save)
    return files
