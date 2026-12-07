"""Local speech-to-text with faster-whisper — no API calls, no credits.

Mixed-language audio is handled by cutting the speech into pause-separated
chunks first, then detecting the language of each chunk and transcribing it in
that language. Whisper's own whole-file detection only looks at the first 30
seconds, which is useless for a video that switches language.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Callable, Optional

from server.models import TranscriptSegment
from server.services.langdetect import break_tie

DEFAULT_MODEL = "small"
MAX_CHUNK_S = 25.0  # Whisper works on 30 s windows
JOIN_GAP_S = 0.6  # speech this close together is one chunk
SAMPLE_RATE = 16000

_model = None
_model_name: Optional[str] = None


class TranscribeCancelled(Exception):
    """Raised between chunks when the caller asked to stop."""


def _load_model():
    global _model, _model_name
    name = os.getenv("WHISPER_MODEL", DEFAULT_MODEL)
    if _model is not None and _model_name == name:
        return _model
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "Local transcription needs faster-whisper: pip install faster-whisper"
        ) from exc
    try:
        _model = WhisperModel(name, device="cpu", compute_type="int8")
    except Exception as exc:
        raise RuntimeError(
            f"Could not load Whisper model '{name}' (first use downloads it): {exc}"
        ) from exc
    _model_name = name
    return _model


def read_wav(path: str):
    """Read the 16 kHz mono 16-bit WAV that extract_audio_wav produces.

    Done here rather than with faster_whisper.audio.decode_audio, which breaks
    on recent PyAV releases.
    """
    import wave

    import numpy as np

    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise RuntimeError("Expected 16 kHz mono 16-bit WAV audio")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def plan_chunks(
    speech: list[tuple[float, float]],
    max_len: float = MAX_CHUNK_S,
    join_gap: float = JOIN_GAP_S,
) -> list[tuple[float, float]]:
    """Group speech spans (start, end in seconds) into chunks of at most
    ``max_len`` seconds, never splitting a span and only joining spans that
    are close together."""
    chunks: list[tuple[float, float]] = []
    for start, end in sorted(speech):
        if chunks:
            c_start, c_end = chunks[-1]
            if start - c_end <= join_gap and end - c_start <= max_len:
                chunks[-1] = (c_start, max(c_end, end))
                continue
        chunks.append((start, end))
    return chunks


def _transcribe_blocking(
    wav_path: str,
    allowed_langs: Optional[list[str]],
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float, float, Optional[float]], None]] = None,
) -> list[TranscriptSegment]:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    model = _load_model()
    audio = read_wav(wav_path)

    spans = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=500))
    speech = [(s["start"] / SAMPLE_RATE, s["end"] / SAMPLE_RATE) for s in spans]

    segments: list[TranscriptSegment] = []
    chunks = plan_chunks(speech)
    total = sum(e - s for s, e in chunks)
    done = 0.0
    t0 = time.monotonic()
    if on_progress:
        on_progress(0.0, total, None)
    for c_start, c_end in chunks:
        if should_stop and should_stop():
            raise TranscribeCancelled()
        chunk = audio[int(c_start * SAMPLE_RATE) : int(c_end * SAMPLE_RATE)]
        lang, _prob, probs = model.detect_language(chunk)
        scores = dict(probs) if probs else {}
        # Only the languages the user said are spoken (when any are known to Whisper).
        pool = [l for l in (allowed_langs or []) if l in scores] or list(scores)
        ranked = sorted(pool, key=lambda l: -scores[l])[:2]
        if ranked:
            lang = ranked[0]
        cands = [(l, scores[l]) for l in ranked]

        parts, _info = model.transcribe(
            chunk, language=lang, beam_size=5, vad_filter=False,
            condition_on_previous_text=False,
        )
        for part in parts:
            text = part.text.strip()
            if not text:
                continue
            segments.append(
                TranscriptSegment(
                    id=uuid.uuid4().hex[:12],
                    speaker_id=None,
                    start_s=round(c_start + part.start, 3),
                    end_s=round(c_start + part.end, 3),
                    source_text=text,
                    lang=break_tie(cands, text) if len(cands) > 1 else lang,
                )
            )
        done += c_end - c_start
        if on_progress:
            # Speech seconds, not video seconds: silence costs almost nothing.
            elapsed = time.monotonic() - t0
            on_progress(done, total, elapsed * (total - done) / done if done else None)
    return segments


async def transcribe(
    wav_path: str,
    allowed_langs: Optional[list[str]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float, float, Optional[float]], None]] = None,
) -> list[TranscriptSegment]:
    """Transcribe a 16 kHz mono WAV into time-stamped, language-tagged segments.

    ``should_stop`` is polled between chunks (a chunk already being decoded
    finishes first); when it returns True, TranscribeCancelled is raised.
    """
    return await asyncio.to_thread(_transcribe_blocking, wav_path, allowed_langs, should_stop, on_progress)
