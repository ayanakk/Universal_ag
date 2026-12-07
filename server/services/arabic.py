"""Keep Arabic speech untouched while Malayalam is dubbed into English.

ElevenLabs translates every segment, Arabic included.  We cannot tell it to
skip a segment, so we post-process instead: segments whose *source* text is
Arabic are found here, and the original audio for those time ranges is mixed
back over the dubbed track (see ``ffmpeg_utils.restore_original_segments``).
Subtitles for those segments keep the original Arabic text.
"""

from __future__ import annotations

import re

from server.models import TranscriptSegment

# Arabic, Arabic Supplement, Extended-A, Presentation Forms A/B.
_ARABIC = re.compile(
    "[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]"
)
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)

# A segment counts as Arabic when at least this share of its letters are
# Arabic script — so one quoted Arabic word inside a Malayalam sentence does
# not leave the whole sentence untranslated.
ARABIC_RATIO = 0.5


def is_arabic_segment(seg: TranscriptSegment) -> bool:
    text = seg.source_text or ""
    letters = _LETTER.findall(text)
    if not letters:
        return False
    arabic = sum(1 for ch in letters if _ARABIC.match(ch))
    return arabic / len(letters) >= ARABIC_RATIO


def keep_arabic(segments: list[TranscriptSegment]) -> list[tuple[float, float]]:
    """Make Arabic segments keep their original text and return their
    (start_s, end_s) ranges so the original audio can be restored."""
    ranges: list[tuple[float, float]] = []
    for seg in segments:
        if is_arabic_segment(seg):
            seg.translation = seg.source_text
            ranges.append((seg.start_s, seg.end_s))
    return ranges
