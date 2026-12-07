"""The cheap dub: translate the transcript, then speak it in a cloned voice.

Instead of sending the video to ElevenLabs Dubbing (billed per video minute), the
transcript is translated elsewhere and only the translated *characters* are paid
for, spoken by ElevenLabs text-to-speech in a voice cloned from the original
speaker. Pure planning helpers live here, plus the ElevenLabs voice and speech
calls; the job flow that ties them together is in ``pipeline.py``.

The calls below follow ElevenLabs' API reference but have not been run against
the real service from this repo; see SETUP.md for what to check on first use.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

import httpx

from server.models import TranscriptSegment
from server.services.dubbing import ELEVENLABS_API_BASE, _headers

V3 = "eleven_v3"
MULTILINGUAL = "eleven_multilingual_v2"
FLASH = "eleven_flash_v2_5"

# Languages each model speaks (ElevenLabs models page). Malayalam is v3 only.
_MULTILINGUAL_LANGS = {
    "en", "ja", "zh", "de", "hi", "fr", "ko", "pt", "it", "es", "ru", "id", "nl", "tr",
    "fil", "pl", "sv", "bg", "ro", "ar", "cs", "el", "fi", "hr", "ms", "sk", "da", "ta", "uk",
}
_FLASH_LANGS = _MULTILINGUAL_LANGS | {"hu", "no", "vi"}

# Dollars per 1,000 characters through the API (ElevenLabs pricing page).
USD_PER_1K_CHARS = {V3: 0.08, MULTILINGUAL: 0.08, FLASH: 0.04}

MAX_ATEMPO = 1.35  # speak up to this much faster to fit a slot before overflowing
MIN_SAMPLE_S = 10.0  # less clean speech than this is not worth cloning
SAMPLE_TARGET_S = 120.0
MIN_SAMPLE_SEG_S = 2.0
TAIL_SLOT_S = 1.5  # room after the very last line


def model_for(lang: str, choice: str = "auto") -> str:
    """The text-to-speech model to use for one target language.

    ``choice``: "auto" (best quality that speaks the language), "flash" (cheapest
    where it can), or "v3" (always the newest). Falls back to v3 when the chosen
    model cannot speak the language (Malayalam).
    """
    base = lang.split("-")[0].lower()
    if choice == "v3":
        return V3
    if choice == "flash":
        return FLASH if base in _FLASH_LANGS else V3
    return MULTILINGUAL if base in _MULTILINGUAL_LANGS else V3


def price_per_char(model_id: str) -> float:
    return USD_PER_1K_CHARS.get(model_id, 0.08) / 1000


def estimate_usd(chars_by_model: dict[str, int]) -> float:
    return round(sum(n * price_per_char(m) for m, n in chars_by_model.items()), 2)


# ---- planning -----------------------------------------------------------------


def plan_segments(
    segments: Iterable[TranscriptSegment],
    ranges: Optional[list[tuple[float, float]]],
    min_text: int = 1,
) -> list[TranscriptSegment]:
    """Transcript lines with words, inside the ticked ranges (all of them if None).

    A line belongs to the range holding its middle. Returned in time order.
    """
    out = []
    for s in sorted(segments, key=lambda s: (s.start_s, s.end_s)):
        text = (s.source_text or "").strip()
        if len(text) < min_text or s.end_s <= s.start_s:
            continue
        mid = (s.start_s + s.end_s) / 2
        if ranges is None or any(a <= mid < b for a, b in ranges):
            out.append(s)
    return out


def shift_segments(
    segments: list[TranscriptSegment], start: float, end: Optional[float]
) -> list[TranscriptSegment]:
    """Re-time lines onto a trimmed section: keep those inside it, 0 = section start."""
    out = []
    for s in segments:
        mid = (s.start_s + s.end_s) / 2
        if mid < start or (end is not None and mid >= end):
            continue
        out.append(s.model_copy(update={"start_s": max(0.0, s.start_s - start), "end_s": s.end_s - start}))
    return out


def slots(segments: list[TranscriptSegment], total: float) -> list[float]:
    """For each line, the time it may run until: the start of the next line."""
    ends = []
    for i, s in enumerate(segments):
        nxt = segments[i + 1].start_s if i + 1 < len(segments) else min(total, s.end_s + TAIL_SLOT_S)
        ends.append(max(nxt, s.end_s))
    return ends


def atempo_for(natural: float, slot: float, limit: float = MAX_ATEMPO) -> float:
    """How much faster to play a clip of ``natural`` seconds to fit ``slot``.

    1.0 when it already fits; otherwise the speed-up needed, capped at ``limit``
    (past that the line runs on into the pause instead of sounding rushed).
    """
    if natural <= slot or slot <= 0:
        return 1.0
    return round(min(natural / slot, limit), 4)


OVERRUN_OK_S = 0.3  # a line may run this far into the next one before it is flagged


def fit_line(natural: float, start: float, slot_end: float) -> tuple[float, str]:
    """(speed-up factor, "ready" or "too_long") for a spoken line of ``natural`` seconds.

    "too_long" when, even at the fastest allowed speed, it still runs more than
    ``OVERRUN_OK_S`` into the next line.
    """
    tempo = atempo_for(natural, slot_end - start)
    overrun = start + natural / tempo - slot_end
    return tempo, ("too_long" if overrun > OVERRUN_OK_S else "ready")


def slot_ends(starts_ends: list[tuple[float, float]], total: float) -> list[float]:
    """For time-ordered (start, end) lines, when each may run until (the next line's start)."""
    out = []
    for i, (s, e) in enumerate(starts_ends):
        nxt = starts_ends[i + 1][0] if i + 1 < len(starts_ends) else min(total, e + TAIL_SLOT_S)
        out.append(max(nxt, e))
    return out


def pick_voice_sample(
    segments: list[TranscriptSegment],
    target_s: float = SAMPLE_TARGET_S,
    min_seg_s: float = MIN_SAMPLE_SEG_S,
) -> list[tuple[float, float]]:
    """Stretches of the original audio to clone the voice from.

    From the language spoken most (the main speaker), take the clearest lines
    (highest confidence, then longest) until about ``target_s`` seconds, and return
    them in time order. Raises if there is too little clean speech.
    """
    secs: dict[str, float] = {}
    for s in segments:
        secs[s.lang or "und"] = secs.get(s.lang or "und", 0.0) + (s.end_s - s.start_s)
    if not secs:
        raise RuntimeError("There is no speech to clone a voice from")
    main = max(secs, key=lambda k: secs[k])
    pool = [s for s in segments if (s.lang or "und") == main and s.end_s - s.start_s >= min_seg_s]
    pool.sort(key=lambda s: (-(s.confidence if s.confidence is not None else 0.5), -(s.end_s - s.start_s)))
    chosen: list[TranscriptSegment] = []
    total = 0.0
    for s in pool:
        if total >= target_s:
            break
        chosen.append(s)
        total += s.end_s - s.start_s
    if total < MIN_SAMPLE_S:
        raise RuntimeError(
            f"Only {total:.0f} s of clear speech was found to clone the voice from; "
            f"at least {MIN_SAMPLE_S:.0f} s is needed. Tick more of the video, or use a different dubbing model."
        )
    chosen.sort(key=lambda s: s.start_s)
    return [(round(s.start_s, 3), round(s.end_s, 3)) for s in chosen]


# ---- ElevenLabs calls ----------------------------------------------------------


def explain_error(what: str, status: int, body: str) -> str:
    if status in (401, 403):
        return (f"ElevenLabs refused {what} ({status}): the API key may not have this permission "
                "(voice cloning needs a paid plan with Instant Voice Cloning).")
    if status == 402:
        return f"ElevenLabs says the account has no credits or quota left for {what}. (402)"
    if status == 422:
        return f"ElevenLabs rejected the {what} request (422): {body[:300]}"
    if status == 429:
        return f"ElevenLabs is rate limiting {what} (429); try again in a minute."
    return f"ElevenLabs {what} failed ({status}): {body[:300]}"


async def clone_voice(sample_path: str, name: str) -> str:
    """Create an Instant Voice Clone from the sample. Returns the voice id."""
    data = Path(sample_path).read_bytes()
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=30.0)) as client:
        try:
            resp = await client.post(
                f"{ELEVENLABS_API_BASE}/voices/add",
                headers=_headers(),
                data={"name": name[:100], "remove_background_noise": "true"},
                files=[("files", ("sample.wav", data, "audio/wav"))],
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Could not reach ElevenLabs to clone the voice: {exc!r}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(explain_error("voice cloning", resp.status_code, resp.text))
    voice_id = resp.json().get("voice_id")
    if not voice_id:
        raise RuntimeError("ElevenLabs voice cloning returned no voice id")
    return voice_id


async def delete_voice(voice_id: str) -> None:
    """Remove the cloned voice so it does not use up a voice slot. Never raises."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            await client.delete(f"{ELEVENLABS_API_BASE}/voices/{voice_id}", headers=_headers())
    except Exception as exc:  # cleanup must not hide the real result
        print(f"Could not delete cloned voice {voice_id}: {exc!r}")


async def speak(
    voice_id: str,
    text: str,
    model_id: str,
    output_path: str,
    previous_text: Optional[str] = None,
    next_text: Optional[str] = None,
) -> str:
    """Speak ``text`` in the cloned voice and save the audio (MP3)."""
    body: dict = {"text": text, "model_id": model_id}
    # Neighbouring lines help the voice flow, but v3 does not take them.
    if model_id != V3:
        if previous_text:
            body["previous_text"] = previous_text
        if next_text:
            body["next_text"] = next_text
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=30.0)) as client:
        try:
            resp = await client.post(
                f"{ELEVENLABS_API_BASE}/text-to-speech/{voice_id}",
                headers=_headers(),
                params={"output_format": "mp3_44100_128"},
                json=body,
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Could not reach ElevenLabs text-to-speech: {exc!r}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(explain_error("text-to-speech", resp.status_code, resp.text))
    Path(output_path).write_bytes(resp.content)
    return output_path
