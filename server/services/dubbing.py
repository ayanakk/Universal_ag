"""ElevenLabs dubbing_v2 API client.

This is a direct port of the TypeScript dubbing.ts service. It handles:
  - Creating a dubbing project (upload + source transcription)
  - Adding a target language (translation + voice cloning + synthesis)
  - Polling for completion
  - Downloading the dubbed audio
  - Fetching and saving the translated transcript / SRT
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Awaitable, Callable, Optional, TypeVar

import httpx

from server.models import (
    AUTO_DETECT,
    DubbingLanguage,
    DubbingProject,
    TranscriptSegment,
)

ELEVENLABS_API_BASE = "https://api.elevenlabs.io/v1"

# dubbing_v2 is the current generation. The legacy POST /v1/dubbing endpoint
# runs dubbing_v1, whose transcription model does not support Malayalam.
DUBBING_MODEL = "dubbing_v2"

POLL_INTERVAL_S = 5
MAX_WAIT_S = 60 * 60  # 1 hour per phase


def _get_api_key() -> str:
    key = os.getenv("ELEVENLABS_API_KEY", "")
    if not key or key == "your_elevenlabs_api_key_here":
        raise RuntimeError("ELEVENLABS_API_KEY not configured. Set it in .env file.")
    return key


def _headers() -> dict[str, str]:
    return {"xi-api-key": _get_api_key()}


def _to_project(data: dict) -> DubbingProject:
    return DubbingProject(
        project_id=data["project_id"],
        status=data["status"],
        language_ids=data.get("language_ids", []),
        duration_sec=(data.get("media") or {}).get("duration_s"),
        has_video=(data.get("media") or {}).get("has_video"),
        error=(data.get("error") or {}).get("message"),
        warnings=[
            w.get("message", str(w)) if isinstance(w, dict) else str(w)
            for w in (data.get("warnings") or [])
        ],
    )


def _to_language(data: dict) -> DubbingLanguage:
    return DubbingLanguage(
        language_id=data["language_id"],
        status=data["status"],
        lossless_audio_url=(data.get("outputs") or {}).get("lossless_audio"),
        error=(data.get("error") or {}).get("message"),
        warnings=[
            w.get("message", str(w)) if isinstance(w, dict) else str(w)
            for w in (data.get("warnings") or [])
        ],
    )


async def _api_request(
    client: httpx.AsyncClient,
    method: str,
    endpoint: str,
    *,
    context: str = "request",
    **kwargs,
) -> dict:
    """Make an authenticated request to the ElevenLabs API."""
    headers = {**_headers(), **kwargs.pop("headers", {})}
    resp = await client.request(
        method,
        f"{ELEVENLABS_API_BASE}{endpoint}",
        headers=headers,
        **kwargs,
    )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"ElevenLabs {context} failed ({resp.status_code}): {resp.text}"
        )
    return resp.json()


# ---- Project (source) lifecycle -------------------------------------------


async def create_project(
    video_path: str, source_language: Optional[str] = None
) -> DubbingProject:
    """Upload the source media and start transcription.

    The project is the source side of a dub — one transcript that any number
    of target languages reuse.

    Passing ``None`` or ``"auto"`` leaves ``source_language`` off the request,
    which is how the API is told to detect the language itself. Sending the
    literal string "auto" is rejected: the field is validated as a BCP-47 tag.
    """
    file_path = Path(video_path)

    form: dict[str, str] = {
        "model_id": DUBBING_MODEL,
        "reference": f"video-translator {file_path.name}"[:500],
    }
    if source_language and source_language.lower() != AUTO_DETECT:
        form["source_language"] = source_language

    async with httpx.AsyncClient(timeout=httpx.Timeout(1800)) as client:
        with open(file_path, "rb") as f:
            data = await _api_request(
                client,
                "POST",
                "/dubbing/project",
                context="dubbing project creation",
                files={"file": (file_path.name, f)},
                data=form,
            )
    return _to_project(data)


async def get_project(project_id: str) -> DubbingProject:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
        data = await _api_request(
            client,
            "GET",
            f"/dubbing/project/{project_id}",
            context="project status check",
        )
    return _to_project(data)


# ---- Language target (dub) lifecycle --------------------------------------


async def create_language_target(
    project_id: str,
    target_language: str,
    cloning_strength: Optional[int] = None,
) -> DubbingLanguage:
    """Add a target language. Voice cloning is inherent to dubbing_v2 — each
    dubbed speaker is matched to the corresponding source speaker, and
    cloning_strength (0-10, default 7) controls how closely.
    """
    body: dict = {"target_language": target_language}
    if cloning_strength is not None:
        body["voice_settings"] = {"cloning_strength": cloning_strength}

    async with httpx.AsyncClient(timeout=httpx.Timeout(60)) as client:
        data = await _api_request(
            client,
            "POST",
            f"/dubbing/project/{project_id}/language",
            context="language target creation",
            headers={"Content-Type": "application/json"},
            json=body,
        )
    return _to_language(data)


async def get_language(project_id: str, language_id: str) -> DubbingLanguage:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
        data = await _api_request(
            client,
            "GET",
            f"/dubbing/project/{project_id}/language/{language_id}",
            context="language status check",
        )
    return _to_language(data)


# ---- Dubbing v1 (the older single-call API) ---------------------------------
#
# Cheaper per minute than v2 (about $0.33/min with a watermark, $0.50 without,
# against $2.20) but each target language is a separate upload. These endpoints
# are written from ElevenLabs' legacy API reference and have NOT been run against
# the real service from here; paths and fields to check on first use are marked.


async def v1_create(
    video_path: str,
    target_lang: str,
    source_lang: Optional[str] = None,
    watermark: bool = False,
) -> str:
    """Upload and start one dub. Returns the dubbing id. Charges for this language now."""
    file_path = Path(video_path)
    form = {
        "target_lang": target_lang,
        # The legacy field defaults to auto-detect when omitted.
        "watermark": "true" if watermark else "false",
        "num_speakers": "0",  # 0 = detect
        "name": f"video-translator {file_path.name}"[:200],
    }
    if source_lang and source_lang.lower() != AUTO_DETECT:
        form["source_lang"] = source_lang
    async with httpx.AsyncClient(timeout=httpx.Timeout(1800)) as client:
        with open(file_path, "rb") as f:
            data = await _api_request(
                client, "POST", "/dubbing", context="dubbing (v1) creation",
                files={"file": (file_path.name, f)}, data=form,
            )
    dubbing_id = data.get("dubbing_id")
    if not dubbing_id:
        raise RuntimeError(f"ElevenLabs dubbing (v1) creation returned no id: {data}")
    return dubbing_id


async def v1_status(dubbing_id: str) -> dict:
    """{"status": "dubbing" | "dubbed" | "failed", "error": ...}"""
    async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
        return await _api_request(
            client, "GET", f"/dubbing/{dubbing_id}", context="dubbing (v1) status check"
        )


async def wait_for_v1(
    dubbing_id: str,
    estimate_s: float,
    on_progress: Optional[Callable[[float], None]] = None,
) -> dict:
    return await _poll(
        "dubbing",
        lambda: v1_status(dubbing_id),
        lambda d: d.get("status") == "dubbed",
        lambda d: (d.get("error") or "") if d.get("status") == "failed" else None,
        estimate_s=estimate_s,
        on_progress=on_progress,
    )


async def v1_download(dubbing_id: str, lang: str, output_path: str) -> str:
    """The dubbed file: an MP4 when the upload was a video, an MP3 for audio."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(600)) as client:
        resp = await client.get(
            f"{ELEVENLABS_API_BASE}/dubbing/{dubbing_id}/audio/{lang}", headers=_headers()
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"ElevenLabs dubbed file download failed ({resp.status_code}): {resp.text[:200]}")
        Path(output_path).write_bytes(resp.content)
    return output_path


def parse_srt(text: str) -> list[TranscriptSegment]:
    """SRT subtitles -> segments (the dubbed language only; v1 gives no source text)."""
    import re

    def secs(t: str) -> float:
        h, m, rest = t.replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(rest)

    out: list[TranscriptSegment] = []
    for block in re.split(r"\n\s*\n", text.strip().replace("\r\n", "\n")):
        lines = [l for l in block.split("\n") if l.strip()]
        timing = next((l for l in lines if "-->" in l), None)
        if not timing:
            continue
        a, b = (x.strip() for x in timing.split("-->"))
        body = " ".join(lines[lines.index(timing) + 1:]).strip()
        out.append(TranscriptSegment(
            id=str(len(out) + 1), start_s=secs(a), end_s=secs(b.split()[0]), translation=body or None,
        ))
    return out


async def v1_transcript(dubbing_id: str, lang: str) -> list[TranscriptSegment]:
    """Best effort: dubbed-language subtitles. CHECK the path/format on first real use."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
        resp = await client.get(
            f"{ELEVENLABS_API_BASE}/dubbing/{dubbing_id}/transcript/{lang}",
            params={"format_type": "srt"}, headers=_headers(),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"ElevenLabs transcript fetch failed ({resp.status_code})")
        return parse_srt(resp.text)


# ---- Polling helpers -------------------------------------------------------

T = TypeVar("T")


async def _poll(
    label: str,
    fetch_state: Callable[[], Awaitable[T]],
    is_done: Callable[[T], bool],
    get_failure: Callable[[T], Optional[str]],
    estimate_s: float,
    on_progress: Optional[Callable[[float], None]] = None,
) -> T:
    started = asyncio.get_event_loop().time()

    while True:
        state = await fetch_state()

        if is_done(state):
            if on_progress:
                on_progress(1.0)
            return state

        failure = get_failure(state)
        if failure is not None:
            raise RuntimeError(
                f"ElevenLabs {label} failed: {failure or 'no reason given'}"
            )

        elapsed = asyncio.get_event_loop().time() - started
        if elapsed > MAX_WAIT_S:
            raise RuntimeError(
                f"ElevenLabs {label} timed out after {int(elapsed)}s"
            )

        if on_progress:
            on_progress(min(elapsed / max(estimate_s, POLL_INTERVAL_S), 0.95))

        await asyncio.sleep(POLL_INTERVAL_S)


async def wait_for_project(
    project_id: str,
    on_progress: Optional[Callable[[float], None]] = None,
) -> DubbingProject:
    """Wait for transcription of the source media to finish."""
    return await _poll(
        "transcription",
        lambda: get_project(project_id),
        lambda p: p.status == "ready",
        lambda p: (p.error or "") if p.status == "failed" else None,
        estimate_s=60,
        on_progress=on_progress,
    )


async def wait_for_language(
    project_id: str,
    language_id: str,
    estimate_s: float,
    on_progress: Optional[Callable[[float], None]] = None,
) -> DubbingLanguage:
    """Wait for a target language to be translated, voiced and rendered."""
    return await _poll(
        "dubbing",
        lambda: get_language(project_id, language_id),
        lambda l: l.status == "completed" and bool(l.lossless_audio_url),
        lambda l: (l.error or "") if l.status == "failed" else None,
        estimate_s=estimate_s,
        on_progress=on_progress,
    )


# ---- Download & transcript ------------------------------------------------


async def download_output(url: str, output_path: str) -> str:
    """Download from a signed output URL — no API key, the signature is the auth."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(300)) as client:
        resp = await client.get(url)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Dubbed audio download failed ({resp.status_code})"
            )
        Path(output_path).write_bytes(resp.content)
    return output_path


async def get_target_transcript(
    project_id: str, language_id: str
) -> list[TranscriptSegment]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30)) as client:
        data = await _api_request(
            client,
            "GET",
            f"/dubbing/project/{project_id}/language/{language_id}/transcript",
            context="transcript fetch",
        )
    return [TranscriptSegment(**seg) for seg in (data.get("segments") or [])]


def _timestamp(seconds: float, sep: str) -> str:
    ms = max(0, round(seconds * 1000))
    h = ms // 3600000
    m = (ms % 3600000) // 60000
    s = (ms % 60000) // 1000
    milli = ms % 1000
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{milli:03d}"


def _segment_text(seg: TranscriptSegment, track: str) -> str:
    """Pick the translated or the original line off a segment.

    ``track="source"`` yields the original-language subtitle, which the dubbing
    transcript already carries — no extra API call and no extra credits.
    """
    if track == "source":
        return (seg.source_text or "").strip()
    return (seg.translation or seg.source_text or "").strip()


def write_srt(
    segments: list[TranscriptSegment],
    output_path: str,
    track: str = "target",
) -> str:
    """Write segments to an SRT subtitle file."""
    lines: list[str] = []
    for i, seg in enumerate(segments, 1):
        lines.append(f"{i}")
        lines.append(
            f"{_timestamp(seg.start_s, ',')} --> {_timestamp(seg.end_s, ',')}"
        )
        lines.append(_segment_text(seg, track))
        lines.append("")

    # Explicit UTF-8: the default encoding is platform-dependent and would
    # mangle (or refuse) non-Latin source text such as Malayalam.
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")
    return output_path


def write_vtt(
    segments: list[TranscriptSegment],
    output_path: str,
    track: str = "target",
) -> str:
    """Write segments to a WebVTT file — the format browsers and the web
    players on YouTube/Vimeo take directly."""
    lines: list[str] = ["WEBVTT", ""]
    for seg in segments:
        lines.append(
            f"{_timestamp(seg.start_s, '.')} --> {_timestamp(seg.end_s, '.')}"
        )
        lines.append(_segment_text(seg, track))
        lines.append("")

    Path(output_path).write_text("\n".join(lines), encoding="utf-8")
    return output_path
