"""Work out which language each transcript segment is in, and group the
segments into contiguous language ranges for the timeline.

Two signals are combined: the language a speech model reported (when there is
one) and the writing system of the text. Script is decisive when it points at
a single language (Malayalam script is Malayalam), and is a sanity check when
it is shared (Arabic script is Arabic, Urdu, Persian ...).
"""

from __future__ import annotations

import unicodedata
from typing import Iterable, Optional

from server.models import TranscriptSegment

UNKNOWN = "und"

# Unicode block name prefix -> script. Names come from unicodedata.name().
_SCRIPT_PREFIXES = {
    "ARABIC": "arabic",
    "MALAYALAM": "malayalam",
    "TAMIL": "tamil",
    "TELUGU": "telugu",
    "KANNADA": "kannada",
    "DEVANAGARI": "devanagari",
    "BENGALI": "bengali",
    "GUJARATI": "gujarati",
    "GURMUKHI": "gurmukhi",
    "SINHALA": "sinhala",
    "THAI": "thai",
    "HEBREW": "hebrew",
    "CYRILLIC": "cyrillic",
    "GREEK": "greek",
    "HANGUL": "hangul",
    "HIRAGANA": "kana",
    "KATAKANA": "kana",
    "CJK": "han",
    "LATIN": "latin",
}

# Languages written in each script. A one-element set means the script alone
# identifies the language.
SCRIPT_LANGS: dict[str, set[str]] = {
    "arabic": {"ar", "ur", "fa", "ps", "sd", "ug", "ckb"},
    "malayalam": {"ml"},
    "tamil": {"ta"},
    "telugu": {"te"},
    "kannada": {"kn"},
    "devanagari": {"hi", "mr", "ne", "sa"},
    "bengali": {"bn", "as"},
    "gujarati": {"gu"},
    "gurmukhi": {"pa"},
    "sinhala": {"si"},
    "thai": {"th"},
    "hebrew": {"he"},
    "greek": {"el"},
    "hangul": {"ko"},
    "kana": {"ja"},
}
# Script -> language to assume when no model hint is available.
_DEFAULT_LANG = {"arabic": "ar", "devanagari": "hi", "bengali": "bn"}

# A script must make up at least this share of the letters to count.
SCRIPT_RATIO = 0.5


def script_of(text: str) -> Optional[str]:
    """Dominant script of the text's letters, or None if there are no letters."""
    counts: dict[str, int] = {}
    total = 0
    for ch in text:
        if not ch.isalpha():
            continue
        total += 1
        name = unicodedata.name(ch, "")
        script = next(
            (s for prefix, s in _SCRIPT_PREFIXES.items() if name.startswith(prefix)),
            "other",
        )
        counts[script] = counts.get(script, 0) + 1
    if not total:
        return None
    script, n = max(counts.items(), key=lambda kv: kv[1])
    return script if n / total >= SCRIPT_RATIO else "mixed"


def _norm(lang: Optional[str]) -> Optional[str]:
    return lang.split("-")[0].lower() if lang else None


def resolve_lang(text: Optional[str], hint: Optional[str] = None) -> str:
    """Best language for a segment from its text and an optional model hint."""
    hint = _norm(hint)
    script = script_of(text or "")

    if script is None:  # nothing readable, trust the model
        return hint or UNKNOWN

    candidates = SCRIPT_LANGS.get(script)
    if candidates:
        if hint in candidates:
            return hint  # model and script agree
        if len(candidates) == 1:
            return next(iter(candidates))  # script alone settles it
        return _DEFAULT_LANG.get(script, UNKNOWN)  # shared script, model disagrees

    if script == "latin":
        # Latin covers dozens of languages; only the model can tell them apart.
        return hint if hint and hint not in _non_latin_langs() else UNKNOWN
    return hint or UNKNOWN


def _non_latin_langs() -> set[str]:
    return {l for langs in SCRIPT_LANGS.values() for l in langs}


def label_segments(segments: Iterable[TranscriptSegment]) -> list[TranscriptSegment]:
    """Set ``lang`` on every segment, using any model hint already there."""
    out = []
    for seg in segments:
        seg.lang = resolve_lang(seg.source_text, seg.lang)
        out.append(seg)
    return out


def build_ranges(segments: list[TranscriptSegment]) -> list[dict]:
    """Merge neighbouring same-language segments into timeline ranges.

    The boundary between two ranges sits in the middle of the silence between
    their segments, so a later cut lands in a pause rather than inside speech.
    """
    ordered = sorted(segments, key=lambda s: (s.start_s, s.end_s))
    groups: list[list[TranscriptSegment]] = []
    for seg in ordered:
        if groups and groups[-1][-1].lang == seg.lang:
            groups[-1].append(seg)
        else:
            groups.append([seg])

    ranges: list[dict] = []
    for i, group in enumerate(groups):
        start, end = group[0].start_s, group[-1].end_s
        if i > 0:
            start = (groups[i - 1][-1].end_s + start) / 2
        if i < len(groups) - 1:
            end = (end + groups[i + 1][0].start_s) / 2
        ranges.append(
            {
                "id": f"r{i}",
                "lang": group[0].lang or UNKNOWN,
                "start": round(start, 3),
                "end": round(end, 3),
                "segment_ids": [s.id for s in group],
                "selected": True,
            }
        )
    return ranges
