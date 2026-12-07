import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from server.models import DubRange, JobStatus, TranscriptSegment
from server.services import translate, tts_dub
from server.services import ranges as rng
from tests.test_dub_ranges import _dominant_hz, _duration, _tone, _video, client, env  # noqa: F401


def seg(i, a, b, text="hello", lang="ml", conf=0.9):
    return TranscriptSegment(id=i, start_s=a, end_s=b, source_text=text, lang=lang, confidence=conf)


# ---- pure helpers ------------------------------------------------------------

def test_model_choice_and_price():
    assert tts_dub.model_for("ml") == tts_dub.V3
    assert tts_dub.model_for("en") == tts_dub.MULTILINGUAL
    assert tts_dub.model_for("en", "flash") == tts_dub.FLASH
    assert tts_dub.model_for("ml", "flash") == tts_dub.V3  # flash cannot speak Malayalam
    assert tts_dub.model_for("en", "v3") == tts_dub.V3
    assert tts_dub.estimate_usd({tts_dub.V3: 1000, tts_dub.FLASH: 1000}) == pytest.approx(0.12)


def test_plan_segments_keeps_text_lines_in_ranges():
    segs = [seg("a", 0, 2), seg("b", 5, 7), seg("c", 9, 11, text=""), seg("d", 15, 17)]
    got = tts_dub.plan_segments(segs, [(4, 8), (14, 18)])
    assert [s.id for s in got] == ["b", "d"]
    assert [s.id for s in tts_dub.plan_segments(segs, None)] == ["a", "b", "d"]


def test_slots_and_atempo():
    segs = [seg("a", 0, 2), seg("b", 5, 6)]
    assert tts_dub.slots(segs, 100) == [5, 7.5]
    assert tts_dub.atempo_for(2, 3) == 1.0
    assert tts_dub.atempo_for(4, 3) == pytest.approx(1.3333, abs=1e-3)
    assert tts_dub.atempo_for(10, 3) == tts_dub.MAX_ATEMPO


def test_voice_sample_uses_main_language_best_lines():
    segs = [seg(str(i), i * 10, i * 10 + 5, lang="ml", conf=0.9) for i in range(4)] + [seg("ar", 50, 60, lang="ar")]
    pieces = tts_dub.pick_voice_sample(segs)
    assert len(pieces) == 4 and pieces == sorted(pieces)
    with pytest.raises(RuntimeError, match="clear speech"):
        tts_dub.pick_voice_sample([seg("x", 0, 3)])


def test_punch_out():
    assert rng.punch_out([(0, 10)], [(2, 4), (8, 12)]) == [(0, 2), (4, 8)]


# ---- translate (mocked HTTP) --------------------------------------------------

def test_translate_batches_and_unescapes(monkeypatch):
    monkeypatch.setenv("GOOGLE_TRANSLATE_API_KEY", "k")
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"data": {"translations": [{"translatedText": f"&#39;{q}&#39;"} for q in body["q"]]}})

    real = httpx.AsyncClient
    monkeypatch.setattr(translate.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    out = asyncio.run(translate.translate([f"t{i}" for i in range(250)], "ml", "zh"))
    assert len(calls) == 3 and calls[0]["target"] == "zh-CN" and calls[0]["source"] == "ml"
    assert out[0] == "'t0'" and out[249] == "'t249'"


def test_translate_needs_a_key(monkeypatch):
    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GOOGLE_TRANSLATE_API_KEY"):
        asyncio.run(translate.translate(["a"], "ml", "en"))


# ---- place_clips with real ffmpeg ----------------------------------------------

def test_place_clips_mutes_only_inside_ranges_and_never_truncates(tmp_path):
    from server.services.ffmpeg_utils import place_clips

    src, clip, out = str(tmp_path / "s.mp4"), str(tmp_path / "c.wav"), str(tmp_path / "o.wav")
    _video(src, 20)          # 300 Hz
    _tone(clip, 1000, 5)     # 5 s clip placed at 4 s, range only 4-8
    asyncio.run(place_clips(src, [(4.0, clip)], [(4, 8)], out))
    assert _duration(out) == pytest.approx(20.0, abs=0.3)
    assert _dominant_hz(out, 1, 3) == pytest.approx(300, abs=30)
    assert _dominant_hz(out, 5, 7) == pytest.approx(1000, abs=30)
    assert _dominant_hz(out, 10, 12) == pytest.approx(300, abs=30)
