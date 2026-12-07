"""Pure helpers for dubbing only parts of a video.

A *range* is ``(start, end)`` seconds in the video's own timeline. The ranges
chosen for dubbing are cut out and joined into one short clip that is sent to
ElevenLabs; the dubbed audio that comes back lives on that joined clip's
timeline and has to be mapped back onto the original one.
"""

from __future__ import annotations

from typing import Iterable, Optional

from server.models import TranscriptSegment

MIN_RANGE_S = 0.5  # shorter pieces are noise, not speech worth dubbing
JOIN_EPS = 0.01  # ranges closer than this are treated as touching

Range = tuple[float, float]


def merge_adjacent(ranges: Iterable[Range]) -> list[Range]:
    """Sort, and join ranges that touch or overlap — one cut instead of two."""
    out: list[Range] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + JOIN_EPS:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def clip_to_section(
    ranges: Iterable[Range], start: Optional[float], end: Optional[float]
) -> list[Range]:
    """Restrict ranges to a trimmed section and shift them to its timeline.

    The job's source may already have been trimmed to ``[start, end]``; the
    ranges were chosen on the full video, so cut them down to the section and
    move them so 0 is the section's first second.
    """
    lo = start or 0.0
    out: list[Range] = []
    for s, e in ranges:
        s2 = max(s, lo)
        e2 = e if end is None else min(e, end)
        if e2 > s2:
            out.append((s2 - lo, e2 - lo))
    return out


def usable(ranges: Iterable[Range], duration: Optional[float] = None) -> list[Range]:
    """Clamp to the video, merge touching ranges, drop slivers."""
    out: list[Range] = []
    for s, e in ranges:
        s = max(0.0, s)
        if duration is not None:
            e = min(e, duration)
        if e - s >= MIN_RANGE_S:
            out.append((s, e))
    return [r for r in merge_adjacent(out) if r[1] - r[0] >= MIN_RANGE_S]


def offsets(ranges: list[Range]) -> list[float]:
    """Where each range starts on the joined clip's timeline."""
    pos, out = 0.0, []
    for s, e in ranges:
        out.append(pos)
        pos += e - s
    return out


def joined_duration(ranges: list[Range]) -> float:
    return sum(e - s for s, e in ranges)


def remap_segments(
    segments: list[TranscriptSegment], ranges: list[Range]
) -> list[TranscriptSegment]:
    """Move transcript times from the joined clip back to the original video.

    A segment is placed using the range its start falls in; its end is clamped
    to that range so it can never spill into a part that was not dubbed.
    """
    offs = offsets(ranges)
    out: list[TranscriptSegment] = []
    for seg in segments:
        idx = None
        for i, ((s, e), off) in enumerate(zip(ranges, offs)):
            if off <= seg.start_s < off + (e - s) or (
                i == len(ranges) - 1 and seg.start_s >= off
            ):
                idx = i
                break
        if idx is None:  # before the first range: pin to its start
            idx = 0
        s, e = ranges[idx]
        off = offs[idx]
        new_start = min(e, s + max(0.0, seg.start_s - off))
        new_end = max(new_start, min(e, s + (seg.end_s - off)))
        out.append(seg.model_copy(update={"start_s": new_start, "end_s": new_end}))
    return out


SILENCE_GAP_S = 1.5  # a pause longer than this inside a range is not dubbed
SPEECH_PAD_S = 0.4  # kept on each side of speech so words are not clipped


def speech_parts(
    start: float,
    end: float,
    spans: Iterable[Range],
    gap: float = SILENCE_GAP_S,
    pad: float = SPEECH_PAD_S,
) -> list[Range]:
    """The pieces of ``[start, end]`` worth dubbing: its speech plus a little pad.

    ``spans`` are known speech stretches (transcript segments). Those inside the
    range whose gap to the next is at most ``gap`` seconds are one piece, so
    ordinary pauses between sentences stay; longer silences are cut out. With no
    speech known in the range, the whole range is kept.
    """
    inside = sorted(
        (max(s, start), min(e, end))
        for s, e in spans
        if start <= (s + e) / 2 < end and min(e, end) > max(s, start)
    )
    if not inside:
        return [(start, end)]
    pieces: list[Range] = [inside[0]]
    for s, e in inside[1:]:
        if s - pieces[-1][1] <= gap:
            pieces[-1] = (pieces[-1][0], max(pieces[-1][1], e))
        else:
            pieces.append((s, e))
    padded = [(max(start, s - pad), min(end, e + pad)) for s, e in pieces]
    return merge_adjacent(padded)


def punch_out(ranges: Iterable[Range], holes: Iterable[Range]) -> list[Range]:
    """``ranges`` with the ``holes`` removed (what is left of each range around them)."""
    out = list(merge_adjacent(ranges))
    for hs, he in sorted(holes):
        nxt: list[Range] = []
        for s, e in out:
            if he <= s or hs >= e:
                nxt.append((s, e))
                continue
            if hs > s:
                nxt.append((s, hs))
            if he < e:
                nxt.append((he, e))
        out = nxt
    return out
