"""Speech-to-text through ElevenLabs Scribe — accurate on Malayalam, billed per hour.

Scribe writes each language in its own script, so (unlike Whisper's output for a
language it cannot write) the script of a word is a reliable sign of the language.
The response has no per-word language field, so segments are labelled from the
script of their words and split where the script changes.
"""

from __future__ import annotations

import math
import os
import uuid
from typing import Callable, Optional

import httpx

from server.models import TranscriptSegment
from server.services import langdetect
from server.services.dubbing import ELEVENLABS_API_BASE, _headers

PAUSE_S = 0.6  # a gap this long starts a new segment
MAX_SEGMENT_S = 15.0
DEFAULT_MODEL = "scribe_v1"
_NON_LATIN = None


def _latin_lang(allowed: Optional[list[str]]) -> str:
    global _NON_LATIN
    if _NON_LATIN is None:
        _NON_LATIN = langdetect._non_latin_langs()
    return next((l for l in allowed or [] if l not in _NON_LATIN), "en")


def word_lang(text: str, allowed: Optional[list[str]]) -> Optional[str]:
    """Language of one word from its script; None for digits and punctuation."""
    script = langdetect.script_of(text)
    if script is None:
        return None
    if script in ("latin", "other", "mixed"):
        return _latin_lang(allowed) if script == "latin" else None
    options = langdetect.SCRIPT_LANGS.get(script, set())
    # A language the user said is spoken wins when the script is shared (Arabic/Urdu).
    for l in allowed or []:
        if l in options:
            return l
    return langdetect.resolve_lang(text)


def _confidence(words: list[dict]) -> Optional[float]:
    """Mean word probability from Scribe's per-word log-probabilities, if sent."""
    probs = [math.exp(w["logprob"]) for w in words if isinstance(w.get("logprob"), (int, float))]
    return round(sum(probs) / len(probs), 2) if probs else None


def group_words(
    words: list[dict], allowed: Optional[list[str]] = None, with_text: bool = True
) -> list[TranscriptSegment]:
    """Scribe words -> segments, split at pauses, long runs and language changes."""
    segments: list[TranscriptSegment] = []
    cur: list[dict] = []
    cur_lang: Optional[str] = None

    def flush() -> None:
        nonlocal cur, cur_lang
        if cur:
            text = "".join(w["text"] for w in cur).strip()
            segments.append(
                TranscriptSegment(
                    id=uuid.uuid4().hex[:12],
                    speaker_id=None,
                    start_s=round(cur[0]["start"], 3),
                    end_s=round(cur[-1]["end"], 3),
                    source_text=text if with_text else None,
                    lang=cur_lang or langdetect.UNKNOWN,
                    confidence=_confidence(cur),
                )
            )
        cur, cur_lang = [], None

    pending_space = ""
    for w in words:
        kind = w.get("type", "word")
        if kind == "spacing":
            pending_space = w.get("text", " ")
            continue
        if kind != "word" or w.get("start") is None or w.get("end") is None:
            continue  # audio events and the like
        lang = word_lang(w["text"], allowed)
        if cur:
            gap = w["start"] - cur[-1]["end"]
            switched = lang is not None and cur_lang is not None and lang != cur_lang
            if gap > PAUSE_S or switched or w["end"] - cur[0]["start"] > MAX_SEGMENT_S:
                flush()
        entry = {"text": (pending_space if cur else "") + w["text"], "start": w["start"], "end": w["end"],
                 "logprob": w.get("logprob")}
        pending_space = ""
        cur.append(entry)
        if cur_lang is None:
            cur_lang = lang
    flush()
    return segments


def explain_error(status: int, body: str) -> str:
    if status in (401, 403):
        return ("ElevenLabs refused the transcription — this API key has no Speech-to-Text "
                f"(Scribe) permission, or it is invalid. ({status})")
    if status == 402:
        return "ElevenLabs says the account has no credits/quota left for transcription. (402)"
    if status == 413:
        return "The audio is too large for one ElevenLabs transcription request. (413)"
    if status == 429:
        return "ElevenLabs is rate limiting this key; try again in a minute. (429)"
    return f"ElevenLabs transcription failed ({status}): {body[:300]}"


async def transcribe(
    wav_path: str,
    allowed_langs: Optional[list[str]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress=None,
    with_text: bool = True,
    model: Optional[str] = None,
) -> list[TranscriptSegment]:
    """Send the audio to Scribe and return language-tagged segments."""
    model_id = model or os.getenv("ELEVENLABS_STT_MODEL", DEFAULT_MODEL)
    with open(wav_path, "rb") as f:
        audio = f.read()
    async with httpx.AsyncClient(timeout=httpx.Timeout(900.0, connect=30.0)) as client:
        try:
            resp = await client.post(
                f"{ELEVENLABS_API_BASE}/speech-to-text",
                headers=_headers(),
                data={
                    "model_id": model_id,
                    "timestamps_granularity": "word",
                    "diarize": "false",
                    "tag_audio_events": "false",
                },
                files={"file": ("audio.wav", audio, "audio/wav")},
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Could not reach ElevenLabs: {exc!r}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(explain_error(resp.status_code, resp.text))
    return group_words(resp.json().get("words") or [], allowed_langs, with_text)
