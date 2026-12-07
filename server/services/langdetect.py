"""Work out which language each transcript segment is in, and group the
segments into contiguous language ranges for the timeline.

The language a speech model reported is what labels a segment. The writing
system of the text is only a fallback when there is no model report (imported
transcripts) and a tie-break when the model's top two languages are close.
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
    """Language of a segment.

    A model hint is trusted: it comes from listening to the audio. The text is
    no guide when the model is weak in a language (it can print Devanagari or
    Sinhala for Malayalam speech), so the script is only used when there is no
    hint at all, as with an imported dubbing transcript.
    """
    hint = _norm(hint)
    if hint and hint != UNKNOWN:
        return hint

    script = script_of(text or "")
    if script is None:
        return UNKNOWN
    candidates = SCRIPT_LANGS.get(script)
    if candidates:
        if len(candidates) == 1:
            return next(iter(candidates))  # script alone settles it
        return _DEFAULT_LANG.get(script, UNKNOWN)  # shared script, no model to ask
    return UNKNOWN  # Latin and the like: only a model can tell


def break_tie(candidates: list[tuple[str, float]], text: Optional[str], margin: float = 0.15) -> str:
    """Pick between the model's two likeliest languages (best first).

    Normally the best. When the two are nearly level and the text is written
    in a script that only the runner-up uses, the runner-up is the better call.
    """
    best = candidates[0][0]
    if len(candidates) < 2 or candidates[0][1] - candidates[1][1] > margin:
        return best
    langs = SCRIPT_LANGS.get(script_of(text or "") or "", set())
    runner = candidates[1][0]
    if langs and best not in langs and runner in langs:
        return runner
    return best


def _non_latin_langs() -> set[str]:
    return {l for langs in SCRIPT_LANGS.values() for l in langs}


def label_segments(segments: Iterable[TranscriptSegment]) -> list[TranscriptSegment]:
    """Set ``lang`` on every segment, using any model hint already there."""
    out = []
    for seg in segments:
        seg.lang = resolve_lang(seg.source_text, seg.lang)
        out.append(seg)
    return out


def absorb_short_runs(segments: list[TranscriptSegment], min_s: float) -> list[TranscriptSegment]:
    """Relabel a short stretch of one language that sits between two stretches
    of another language, so a few Arabic words inside Malayalam stay Malayalam.

    A stretch is a run of neighbouring segments with the same language. Only
    stretches shorter than ``min_s`` seconds with the same language on both
    sides are changed; the beginning and end of the video are left alone.
    """
    if min_s <= 0:
        return segments
    ordered = sorted(segments, key=lambda s: (s.start_s, s.end_s))
    while True:
        runs: list[list[TranscriptSegment]] = []
        for seg in ordered:
            if runs and runs[-1][0].lang == seg.lang:
                runs[-1].append(seg)
            else:
                runs.append([seg])
        length = lambda r: max(s.end_s for s in r) - r[0].start_s
        # One short stretch, or two in a row, between the same language on both sides.
        cands = []
        for i in range(1, len(runs) - 1):
            for n in (1, 2):
                if i + n >= len(runs):
                    break
                if runs[i - 1][0].lang != runs[i + n][0].lang:
                    continue
                group = [x for r in runs[i : i + n] for x in r]
                if max(x.end_s for x in group) - group[0].start_s < min_s:
                    cands.append((max(x.end_s for x in group) - group[0].start_s, i, n))
        if not cands:
            return ordered
        _len, i, n = min(cands)
        for r in runs[i : i + n]:
            for seg in r:
                seg.lang = runs[i - 1][0].lang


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

    first = [g[0].start_s for g in groups]
    last = [max(s.end_s for s in g) for g in groups]  # segments can overlap
    # Boundary i sits between group i and i+1. Overlapping speech would put it
    # before the group's own start, so keep the boundaries in order and inside
    # the groups they separate.
    bounds: list[float] = []
    for i in range(len(groups) - 1):
        b = (last[i] + first[i + 1]) / 2
        lo = max(first[i], bounds[-1] if bounds else first[i])
        b = min(max(b, lo), max(last[i + 1], lo))
        bounds.append(b)

    ranges: list[dict] = []
    for i, group in enumerate(groups):
        start = bounds[i - 1] if i > 0 else first[i]
        end = bounds[i] if i < len(groups) - 1 else last[i]
        ranges.append(
            {
                "id": f"r{i}",
                "lang": group[0].lang or UNKNOWN,
                "start": round(start, 3),
                "end": round(max(start, end), 3),
                "segment_ids": [s.id for s in group],
                "selected": True,
            }
        )
    return ranges
