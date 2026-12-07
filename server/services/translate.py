"""Text translation through Google Cloud Translation (v2, API key).

ElevenLabs has no translation API outside Dubbing, so the cheap "translate then
speak" dub translates the transcript here. Billed per character by Google (about
$20 per million after a free monthly allowance), a fraction of a cent per video.
"""

from __future__ import annotations

import html
import os
from typing import Optional

import httpx

TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"
BATCH = 100  # the API allows 128 strings per request; stay under it
BATCH_CHARS = 20000  # and about 30k characters

# Google's codes differ from ours for a few languages.
_GOOGLE_CODES = {"zh": "zh-CN", "he": "iw", "jv": "jw"}


def _code(lang: str) -> str:
    base = lang.split("-")[0].lower()
    return _GOOGLE_CODES.get(base, base)


def _key() -> str:
    key = os.getenv("GOOGLE_TRANSLATE_API_KEY", "")
    if not key:
        raise RuntimeError(
            "GOOGLE_TRANSLATE_API_KEY is not set. Add a Cloud Translation API key to .env "
            "to use the translate + voice clone method."
        )
    return key


def explain_error(status: int, body: str) -> str:
    if status in (400, 403) and "API key" in body:
        return f"Google Translate rejected the API key ({status}). Check GOOGLE_TRANSLATE_API_KEY."
    if status == 403:
        return ("Google Translate refused the request (403): the Cloud Translation API may not be "
                "enabled for this key, or billing is off.")
    if status == 429:
        return "Google Translate is rate limiting this key (429); try again in a minute."
    return f"Google Translate failed ({status}): {body[:300]}"


def _batches(texts: list[str]) -> list[list[int]]:
    """Indexes of ``texts`` grouped into requests within the string and size limits."""
    out: list[list[int]] = []
    chars = 0
    for i, t in enumerate(texts):
        if not out or len(out[-1]) >= BATCH or chars + len(t) > BATCH_CHARS:
            out.append([])
            chars = 0
        out[-1].append(i)
        chars += len(t)
    return out


async def translate(texts: list[str], source: Optional[str], target: str) -> list[str]:
    """Translate each string. ``source`` None lets Google detect it."""
    if not texts:
        return []
    key = _key()
    result = [""] * len(texts)
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        for group in _batches(texts):
            body: dict = {"q": [texts[i] for i in group], "target": _code(target), "format": "text"}
            if source and source != "und":
                body["source"] = _code(source)
            try:
                resp = await client.post(TRANSLATE_URL, params={"key": key}, json=body)
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Could not reach Google Translate: {exc!r}") from exc
            if resp.status_code >= 400:
                raise RuntimeError(explain_error(resp.status_code, resp.text))
            items = resp.json().get("data", {}).get("translations", [])
            if len(items) != len(group):
                raise RuntimeError("Google Translate returned a different number of lines than were sent")
            for i, item in zip(group, items):
                result[i] = html.unescape(item.get("translatedText", ""))
    return result
