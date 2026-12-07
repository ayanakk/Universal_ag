"""Local speech-to-text with faster-whisper — no API calls, no credits.

Mixed-language audio is handled by cutting the speech into pause-separated
chunks first, then detecting the language of each chunk and transcribing it in
that language. Whisper's own whole-file detection only looks at the first 30
seconds, which is useless for a video that switches language.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
import uuid
from typing import Callable, Optional

from server.models import TranscriptSegment
from server.services import langdetect
from server.services.langdetect import break_tie

DEFAULT_MODEL = "small"
MAX_CHUNK_S = 25.0  # Whisper works on 30 s windows
JOIN_GAP_S = 0.6  # speech this close together is one chunk
SAMPLE_RATE = 16000

_model = None
_model_name: Optional[str] = None


class TranscribeCancelled(Exception):
    """Raised between chunks when the caller asked to stop."""


def _load_model(name: Optional[str] = None):
    global _model, _model_name
    name = name or os.getenv("WHISPER_MODEL", DEFAULT_MODEL)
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


LOW_CONFIDENCE = 0.5  # below this a line is shown greyed out


def segment_confidence(
    avg_logprob: Optional[float], compression_ratio: Optional[float], text: str, lang: Optional[str]
) -> float:
    """0..1 trust in one decoded segment.

    Starts from the model's own average token probability, and is capped low for
    the two tell-tale signs of garbage: repetitive output, and text written in a
    script the language is not written in (a model printing Devanagari for
    Malayalam speech).
    """
    conf = math.exp(avg_logprob) if avg_logprob is not None else 0.5
    if compression_ratio is not None and compression_ratio > 2.4:
        conf = min(conf, 0.2)
    script = langdetect.script_of(text)
    expected = langdetect.SCRIPT_LANGS
    if script in expected and lang and lang not in expected[script]:
        conf = min(conf, 0.2)
    return round(max(0.0, min(1.0, conf)), 2)


WINDOW_S = 6.0  # language-only mode: one language guess per this much speech
MIN_WINDOW_S = 2.0  # a shorter tail is merged into the window before it


def split_windows(
    speech: list[tuple[float, float]], size: float = WINDOW_S, minimum: float = MIN_WINDOW_S
) -> list[tuple[float, float]]:
    """Cut speech spans into windows of about ``size`` seconds. Short windows
    give a finer timeline than the 25 s chunks used for transcription."""
    out: list[tuple[float, float]] = []
    for start, end in sorted(speech):
        pieces: list[tuple[float, float]] = []
        t = start
        while t < end:
            pieces.append((t, min(end, t + size)))
            t += size
        if len(pieces) > 1 and pieces[-1][1] - pieces[-1][0] < minimum:
            last = pieces.pop()
            pieces[-1] = (pieces[-1][0], last[1])
        out.extend(pieces)
    return out


CONTEXT_S = 10.0  # audio a short window may borrow to decide its language
TRUST_SHARE = 0.7  # a window's own guess is kept when it is this clear-cut


def pick_scores(
    own: dict[str, float], context: dict[str, float], allowed: Optional[list[str]]
) -> dict[str, float]:
    """Language scores to use for one window.

    A couple of seconds of audio often gives meaningless scores (everything
    around 0.1), and the best of a short allowed list then wins by a hair. When
    the window's own scores are not clear-cut among the allowed languages, use
    the scores for the audio around it, which has enough speech to decide.
    """
    pool = [l for l in (allowed or []) if l in own] or list(own)
    total = sum(own[l] for l in pool) or 1.0
    best = max((own[l] for l in pool), default=0.0)
    return own if best / total >= TRUST_SHARE and best >= 0.3 else context


def smooth_languages(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """A single window whose language differs from two agreeing neighbours is
    almost always a wrong guess; give it the neighbours' language."""
    for i in range(1, len(segments) - 1):
        a, b, c = segments[i - 1].lang, segments[i].lang, segments[i + 1].lang
        if a == c and b != a:
            segments[i].lang = a
    return segments


def _transcribe_blocking(
    wav_path: str,
    allowed_langs: Optional[list[str]],
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float, float, Optional[float]], None]] = None,
    with_text: bool = True,
    model_name: Optional[str] = None,
) -> list[TranscriptSegment]:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    model = _load_model(model_name)
    audio = read_wav(wav_path)

    spans = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=500))
    speech = [(s["start"] / SAMPLE_RATE, s["end"] / SAMPLE_RATE) for s in spans]

    segments: list[TranscriptSegment] = []
    chunks = plan_chunks(speech) if with_text else split_windows(speech)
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
        if not with_text and c_end - c_start < CONTEXT_S:
            pad = (CONTEXT_S - (c_end - c_start)) / 2
            wide = audio[int(max(0.0, c_start - pad) * SAMPLE_RATE) : int((c_end + pad) * SAMPLE_RATE)]
            _l, _p, wide_probs = model.detect_language(wide)
            scores = pick_scores(scores, dict(wide_probs) if wide_probs else {}, allowed_langs)
        # Only the languages the user said are spoken (when any are known to Whisper).
        pool = [l for l in (allowed_langs or []) if l in scores] or list(scores)
        ranked = sorted(pool, key=lambda l: -scores[l])[:2]
        if ranked:
            lang = ranked[0]
        cands = [(l, scores[l]) for l in ranked]

        if not with_text:
            # Language only: no decoding, so no garbled text and far less time.
            segments.append(
                TranscriptSegment(
                    id=uuid.uuid4().hex[:12], speaker_id=None,
                    start_s=round(c_start, 3), end_s=round(c_end, 3),
                    source_text=None, lang=break_tie(cands, None) if cands else lang,
                )
            )
            done += c_end - c_start
            if on_progress:
                elapsed = time.monotonic() - t0
                on_progress(done, total, elapsed * (total - done) / done if done else None)
            continue

        parts, _info = model.transcribe(
            chunk, language=lang, beam_size=5, vad_filter=False,
            condition_on_previous_text=False,
        )
        for part in parts:
            text = part.text.strip()
            if not text:
                continue
            label = break_tie(cands, text) if len(cands) > 1 else lang
            segments.append(
                TranscriptSegment(
                    id=uuid.uuid4().hex[:12],
                    speaker_id=None,
                    start_s=round(c_start + part.start, 3),
                    end_s=round(c_start + part.end, 3),
                    source_text=text,
                    lang=label,
                    confidence=segment_confidence(
                        getattr(part, "avg_logprob", None),
                        getattr(part, "compression_ratio", None), text, label),
                )
            )
        done += c_end - c_start
        if on_progress:
            # Speech seconds, not video seconds: silence costs almost nothing.
            elapsed = time.monotonic() - t0
            on_progress(done, total, elapsed * (total - done) / done if done else None)
    return segments if with_text else smooth_languages(segments)


async def transcribe(
    wav_path: str,
    allowed_langs: Optional[list[str]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float, float, Optional[float]], None]] = None,
    with_text: bool = True,
    model: Optional[str] = None,
) -> list[TranscriptSegment]:
    """Transcribe a 16 kHz mono WAV into time-stamped, language-tagged segments.

    ``should_stop`` is polled between chunks (a chunk already being decoded
    finishes first); when it returns True, TranscribeCancelled is raised.
    """
    return await asyncio.to_thread(_transcribe_blocking, wav_path, allowed_langs, should_stop, on_progress, with_text, model)
