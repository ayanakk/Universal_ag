import importlib
import io
import sqlite3

import pytest
from fastapi.testclient import TestClient

from server.models import TranscriptSegment
from server.services import langdetect
from server.services.whisper_stt import plan_chunks

# Same shape as a dubbing_v2 transcript: Arabic first, then Malayalam.
DUBBING_SEGMENTS = [
    {"id": "a1", "speaker_id": "speaker_0", "start_s": 0.88, "end_s": 2.84,
     "source_text": "بسم الله الرحمن الرحيم", "translation": "بسم الله الرحمن الرحيم"},
    {"id": "a2", "speaker_id": "speaker_0", "start_s": 4.5, "end_s": 9.76,
     "source_text": "الحمد لله الذي هدانا لهذا", "translation": "x"},
    {"id": "m1", "speaker_id": "speaker_0", "start_s": 24.5, "end_s": 25.64,
     "source_text": "കാരുണ്യവാനായ", "translation": "May the most Merciful"},
    {"id": "m2", "speaker_id": "speaker_0", "start_s": 26.9, "end_s": 29.64,
     "source_text": "സർവ്വലോക നിയന്താവായ അല്ലാഹുവിന്റെ", "translation": "y"},
]


def _segs(items=DUBBING_SEGMENTS):
    return [TranscriptSegment(**s) for s in items]


# ---- langdetect ------------------------------------------------------------

def test_model_hint_wins_over_the_text_script():
    # Whisper garbles Malayalam speech into other scripts; its language report is the better guide.
    assert langdetect.resolve_lang("महताया अनिग्रह", hint="ml") == "ml"
    assert langdetect.resolve_lang("بسم الله", hint="ml") == "ml"
    assert langdetect.resolve_lang("യൂ", hint="ml-IN") == "ml"


def test_script_is_the_fallback_without_a_hint():
    assert langdetect.resolve_lang("കാരുണ്യവാനായ") == "ml"
    assert langdetect.resolve_lang("بسم الله") == "ar"
    assert langdetect.resolve_lang("یہ اردو ہے", hint="ur") == "ur"


def test_script_breaks_a_close_tie_only():
    pick = langdetect.break_tie
    assert pick([("ml", 0.5), ("ar", 0.45)], "بسم الله") == "ar"        # close, text only fits Arabic
    assert pick([("ml", 0.5), ("ar", 0.45)], "hello") == "ml"            # script says nothing
    assert pick([("ml", 0.9), ("ar", 0.05)], "بسم الله") == "ml"         # not close: model wins
    assert pick([("ar", 0.5), ("ml", 0.45)], "بسم الله") == "ar"         # best already fits
    assert pick([("ml", 1.0)], "x") == "ml"


def test_overlapping_segments_never_give_a_backwards_range():
    mk = lambda i, a, b, l: TranscriptSegment(id=i, start_s=a, end_s=b, source_text="x", lang=l)
    segs = [mk("1", 90, 105, "ml"), mk("2", 95, 100, "si"), mk("3", 96, 101, "ml"), mk("4", 101, 112, "he")]
    ranges = langdetect.build_ranges(segs)
    assert all(r["start"] <= r["end"] for r in ranges)
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(ranges, ranges[1:]))  # in order, no overlap


def test_latin_needs_the_model():
    assert langdetect.resolve_lang("hello there") == langdetect.UNKNOWN
    assert langdetect.resolve_lang("hello there", hint="en") == "en"
    assert langdetect.resolve_lang("...", hint="en") == "en"


def test_build_ranges_merges_and_splits_in_the_gap():
    segs = langdetect.label_segments(_segs())
    ranges = langdetect.build_ranges(segs)
    assert [r["lang"] for r in ranges] == ["ar", "ml"]
    assert ranges[0]["segment_ids"] == ["a1", "a2"]
    # boundary is the middle of the silence between 9.76 and 24.5
    assert ranges[0]["end"] == ranges[1]["start"] == pytest.approx((9.76 + 24.5) / 2, abs=1e-3)
    assert ranges[0]["start"] == 0.88 and ranges[1]["end"] == 29.64
    assert all(r["selected"] for r in ranges)


def test_alternating_languages_do_not_merge():
    items = [
        {"id": "1", "start_s": 0, "end_s": 1, "source_text": "بسم الله"},
        {"id": "2", "start_s": 2, "end_s": 3, "source_text": "കാരുണ്യവാനായ"},
        {"id": "3", "start_s": 4, "end_s": 5, "source_text": "الحمد لله"},
    ]
    ranges = langdetect.build_ranges(langdetect.label_segments(_segs(items)))
    assert [r["lang"] for r in ranges] == ["ar", "ml", "ar"]


def test_plan_chunks_respects_gap_and_max_length():
    assert plan_chunks([(0, 5), (5.3, 9)]) == [(0, 9)]            # close: joined
    assert plan_chunks([(0, 5), (7, 9)]) == [(0, 5), (7, 9)]      # far apart: split
    assert plan_chunks([(0, 20), (20.2, 30)]) == [(0, 20), (20.2, 30)]  # too long: split
    assert plan_chunks([]) == []


# ---- routes ----------------------------------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects"))
    import server.paths, server.db
    importlib.reload(server.paths)
    importlib.reload(server.db)
    import server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main
    for m in (server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main):
        importlib.reload(m)
    return TestClient(server.main.app)


def _project_with_video(client, video):
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    r = client.post(f"/api/projects/{pid}/video", files={"video": ("c.mp4", io.BytesIO(video), "video/mp4")})
    assert r.status_code == 200, r.text
    return pid


def test_analysis_before_transcribe_and_without_video(client):
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    assert client.get(f"/api/projects/{pid}/analysis").json() == {"status": "none"}
    assert client.post(f"/api/projects/{pid}/transcribe").status_code == 400
    assert client.get("/api/projects/nope/analysis").status_code == 404


def test_import_edit_and_persist(client):
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    r = client.post(f"/api/projects/{pid}/analysis/import", json=DUBBING_SEGMENTS)
    assert r.status_code == 200
    a = r.json()
    assert a["status"] == "done" and a["source"] == "import"
    assert [x["lang"] for x in a["ranges"]] == ["ar", "ml"]
    assert a["duration"] == pytest.approx(29.64)

    # also accepts {"segments": [...]} and "text" instead of "source_text"
    r = client.post(f"/api/projects/{pid}/analysis/import",
                    json={"segments": [{"start_s": 0, "end_s": 1, "text": "بسم الله"}]})
    assert r.status_code == 200 and r.json()["ranges"][0]["lang"] == "ar"
    client.post(f"/api/projects/{pid}/analysis/import", json=DUBBING_SEGMENTS)

    r = client.put(f"/api/projects/{pid}/analysis/ranges",
                   json=[{"id": "r0", "selected": False}, {"id": "r1", "lang": "ml"}])
    a = r.json()
    assert a["ranges"][0]["selected"] is False and a["ranges"][1]["selected"] is True

    # relabel flows down to the segments and survives a re-read
    client.put(f"/api/projects/{pid}/analysis/ranges", json=[{"id": "r0", "lang": "ur"}])
    got = client.get(f"/api/projects/{pid}/analysis").json()
    assert got["ranges"][0]["lang"] == "ur"
    assert {s["lang"] for s in got["segments"] if s["id"] in ("a1", "a2")} == {"ur"}

    assert client.put(f"/api/projects/{pid}/analysis/ranges", json=[{"id": "zz"}]).status_code == 404
    assert client.put(f"/api/projects/{pid}/analysis/ranges", json=[{"id": "r0", "lang": " "}]).status_code == 400
    assert client.post(f"/api/projects/{pid}/analysis/import", json=[]).status_code == 400
    assert client.post(f"/api/projects/{pid}/analysis/import", json=[{"start_s": "x"}]).status_code == 400


def test_edit_requires_analysis(client):
    pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
    assert client.put(f"/api/projects/{pid}/analysis/ranges", json=[]).status_code == 409


def test_transcribe_runs_in_background_with_mocked_whisper(client, tiny_video, monkeypatch):
    import server.project_routes as pr

    async def fake_duration(path): return 30.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        return [TranscriptSegment(id="x1", start_s=0, end_s=2, source_text="بسم الله", lang="ar"),
                TranscriptSegment(id="x2", start_s=3, end_s=5, source_text="കാരുണ്യവാനായ", lang="ml")]
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)

    pid = _project_with_video(client, tiny_video)
    assert client.post(f"/api/projects/{pid}/transcribe").json() == {"status": "running"}
    a = client.get(f"/api/projects/{pid}/analysis").json()  # TestClient runs the task before returning
    assert a["status"] == "done" and a["source"] == "whisper" and a["duration"] == 30.0
    assert [r["lang"] for r in a["ranges"]] == ["ar", "ml"]

    # replacing the video discards the stale transcript
    client.post(f"/api/projects/{pid}/video", files={"video": ("d.mp4", io.BytesIO(tiny_video), "video/mp4")})
    assert client.get(f"/api/projects/{pid}/analysis").json() == {"status": "none"}


def test_transcribe_failure_is_reported_and_retryable(client, tiny_video, monkeypatch):
    import server.project_routes as pr

    async def fake_duration(path): return 10.0
    async def boom(video, out): raise RuntimeError("ffmpeg failed: no audio stream")
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", boom)

    pid = _project_with_video(client, tiny_video)
    client.post(f"/api/projects/{pid}/transcribe")
    a = client.get(f"/api/projects/{pid}/analysis").json()
    assert a["status"] == "failed" and "no audio stream" in a["error"]
    assert client.post(f"/api/projects/{pid}/transcribe").status_code == 200  # retry allowed


def test_running_guard_and_restart_recovery(client, tiny_video):
    import server.db as db
    pid = _project_with_video(client, tiny_video)
    db.update_project(pid, analysis={"status": "running"})
    assert client.post(f"/api/projects/{pid}/transcribe").status_code == 409
    assert db.fail_interrupted_analyses() == 1
    assert client.get(f"/api/projects/{pid}/analysis").json()["status"] == "failed"


def test_migration_adds_analysis_column_to_old_database(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects"))
    import server.paths, server.db as db
    importlib.reload(server.paths); importlib.reload(db)
    (tmp_path / "data").mkdir()
    conn = sqlite3.connect(tmp_path / "data" / "app.db")
    conn.executescript("""CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '', source_lang TEXT NOT NULL DEFAULT 'ml',
        target_langs TEXT NOT NULL DEFAULT '["en"]', subtitles INTEGER NOT NULL DEFAULT 1,
        output_type TEXT NOT NULL DEFAULT 'video', start_time REAL, end_time REAL, source_url TEXT,
        video_filename TEXT, video_path TEXT, video_size INTEGER, last_job_id TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO projects (id,name,created_at,updated_at) VALUES ('old','Old','t','t');""")
    conn.commit(); conn.close()

    db.init_db()
    db.init_db()  # idempotent
    p = db.get_project("old")
    assert p["name"] == "Old" and p["analysis"] is None
    db.update_project("old", analysis={"status": "done"})
    assert db.get_project("old")["analysis"] == {"status": "done"}


# ---- whisper wiring (fake model; the real model is exercised on a real machine)

def test_whisper_pipeline_with_fake_model(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes((np.zeros(16000 * 40)).astype("int16").tobytes())
    assert len(w.read_wav(str(wav))) == 16000 * 40

    class Part:
        def __init__(self, s, e, t): self.start, self.end, self.text = s, e, t

    class FakeModel:
        def detect_language(self, chunk):
            # first chunk sounds Arabic, second Malayalam; 'en' is the overall favourite
            lang = "ar" if self.calls == 0 else "ml"
            self.calls += 1
            return "en", 0.9, [("en", 0.9), ("ar", 0.05 if lang == "ml" else 0.5), ("ml", 0.5 if lang == "ml" else 0.05)]
        calls = 0
        def transcribe(self, chunk, language=None, **kw):
            text = "بسم الله" if language == "ar" else "കാരുണ്യവാനായ"
            return [Part(0.5, 2.0, text)], None

    monkeypatch.setattr(w, "_load_model", lambda name=None: FakeModel())
    monkeypatch.setattr(vad, "get_speech_timestamps",
                        lambda audio, opts=None: [{"start": 16000 * 1, "end": 16000 * 5},
                                                  {"start": 16000 * 30, "end": 16000 * 35}])
    segs = w._transcribe_blocking(str(wav), ["ar", "ml"])  # 'en' not allowed
    assert [(s.lang, s.start_s, s.end_s) for s in segs] == [("ar", 1.5, 3.0), ("ml", 30.5, 32.0)]
    assert [langdetect.resolve_lang(s.source_text, s.lang) for s in segs] == ["ar", "ml"]


def test_spoken_languages_are_saved_and_limit_whisper(client, tiny_video, monkeypatch):
    import server.project_routes as pr
    pid = _project_with_video(client, tiny_video)
    assert client.get(f"/api/projects/{pid}").json()["spoken_langs"] == []
    r = client.patch(f"/api/projects/{pid}", json={"spoken_langs": ["ml", "ar", "ml"]})
    assert r.json()["spoken_langs"] == ["ml", "ar"]

    seen = {}
    async def fake_duration(path): return 10.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        seen["allowed"] = allowed_langs
        return [TranscriptSegment(id="x", start_s=0, end_s=2, source_text="x", lang="ml")]
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)
    client.post(f"/api/projects/{pid}/transcribe")
    assert seen["allowed"] == ["ml", "ar"]
    client.patch(f"/api/projects/{pid}", json={"spoken_langs": []})
    client.post(f"/api/projects/{pid}/transcribe")
    assert seen["allowed"] is None


def test_whisper_labels_from_the_allowed_languages_only(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 10, dtype="int16").tobytes())

    used = []

    class Part:
        start, end, text = 0.0, 1.0, "महताया"  # garbled script must not change the label

    class Fake:
        def detect_language(self, chunk):
            return "pa", 0.5, [("pa", 0.5), ("ml", 0.3), ("ar", 0.1), ("en", 0.1)]
        def transcribe(self, chunk, language=None, **kw):
            used.append(language); return [Part()], None

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [{"start": 16000, "end": 48000}])
    segs = w._transcribe_blocking(str(wav), ["ml", "ar", "xx"])  # unknown codes are ignored
    assert used == ["ml"] and [s.lang for s in segs] == ["ml"]
    segs = w._transcribe_blocking(str(wav), None)
    assert used[-1] == "pa"  # no list: Whisper's own choice


def test_windows_split_speech_finely_and_keep_no_tiny_tail():
    from server.services.whisper_stt import split_windows
    w = split_windows([(0, 13), (20, 21)])
    assert w == [(0, 6), (6, 13), (20, 21)]  # the 1 s tail joins the window before it
    assert split_windows([(0, 12)]) == [(0, 6), (6, 12)]


def test_one_odd_window_between_agreeing_neighbours_is_smoothed():
    from server.services.whisper_stt import smooth_languages
    mk = lambda i, l: TranscriptSegment(id=str(i), start_s=i, end_s=i + 1, lang=l)
    got = smooth_languages([mk(0, "ml"), mk(1, "hi"), mk(2, "ml"), mk(3, "ar"), mk(4, "ar"), mk(5, "ml")])
    assert [s.lang for s in got] == ["ml", "ml", "ml", "ar", "ar", "ml"]


def test_language_only_mode_makes_a_timeline_without_text(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 30, dtype="int16").tobytes())
    decoded = []

    class Fake:
        def detect_language(self, chunk):
            if len(chunk) > 16000 * 7:  # the wider context clip: same answer as the window it surrounds
                lang = self.last
            else:
                n = len(decoded)
                decoded.append(1)
                lang = self.last = "ar" if n < 2 else "ml"
            return lang, 0.9, [(lang, 0.9), ("hi", 0.05)]
        def transcribe(self, *a, **k):
            raise AssertionError("must not decode in language-only mode")

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [{"start": 0, "end": 16000 * 24}])
    segs = w._transcribe_blocking(str(wav), ["ar", "ml"], with_text=False)
    assert [s.lang for s in segs] == ["ar", "ar", "ml", "ml"] and all(s.source_text is None for s in segs)
    ranges = langdetect.build_ranges(langdetect.label_segments(segs))
    assert [(r["lang"], r["start"], r["end"]) for r in ranges] == [("ar", 0, 12), ("ml", 12, 24)]


def test_transcribe_route_passes_the_text_switch(client, tiny_video, monkeypatch):
    import server.project_routes as pr
    seen = []

    async def fake_duration(path): return 10.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        seen.append(with_text)
        return [TranscriptSegment(id="x", start_s=0, end_s=2, source_text=None, lang="ml")]
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)
    pid = _project_with_video(client, tiny_video)
    client.post(f"/api/projects/{pid}/transcribe", json={"text": False})
    assert client.get(f"/api/projects/{pid}/analysis").json()["with_text"] is False
    client.post(f"/api/projects/{pid}/transcribe")
    assert client.get(f"/api/projects/{pid}/analysis").json()["with_text"] is True
    assert seen == [False, True]


# ---- engine choice: Whisper size and ElevenLabs Scribe ---------------------

def _w(text, a, b, kind="word"):
    return {"text": text, "start": a, "end": b, "type": kind}


def test_scribe_words_group_by_script_pause_and_length():
    from server.services.scribe_stt import group_words
    words = [
        _w("بسم", 0.0, 0.5), _w(" ", 0.5, 0.5, "spacing"), _w("الله", 0.5, 1.0),
        _w("കാരുണ്യ", 1.1, 1.8), _w(" ", 1.8, 1.8, "spacing"), _w("വാനായ", 1.8, 2.4),   # script change, no pause
        _w("(laughs)", 2.5, 3.0, "audio_event"),                                          # ignored
        _w("hello", 4.0, 4.5),                                                            # pause 1.6 s, Latin
    ]
    segs = group_words(words, ["ml", "ar"])
    assert [(s.lang, s.source_text) for s in segs] == [
        ("ar", "بسم الله"), ("ml", "കാരുണ്യ വാനായ"), ("en", "hello")]
    assert segs[0].start_s == 0.0 and segs[1].end_s == 2.4


def test_scribe_digits_and_punctuation_do_not_split_and_text_can_be_dropped():
    from server.services.scribe_stt import group_words
    words = [_w("കാരുണ്യ", 0, 1), _w("1", 1, 1.2), _w("!", 1.2, 1.3), _w("വാനായ", 1.3, 2)]
    segs = group_words(words, None, with_text=False)
    assert len(segs) == 1 and segs[0].lang == "ml" and segs[0].source_text is None


def test_scribe_prefers_a_listed_language_for_a_shared_script():
    from server.services.scribe_stt import group_words
    assert group_words([_w("یہ", 0, 1)], ["ur"])[0].lang == "ur"
    assert group_words([_w("یہ", 0, 1)], None)[0].lang == "ar"


def test_scribe_request_and_errors(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from server.services import scribe_stt

    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    wav = tmp_path / "a.wav"; wav.write_bytes(b"RIFFxxxx")
    sent = {}

    def handler(request):
        sent["url"] = str(request.url); sent["key"] = request.headers["xi-api-key"]
        sent["body"] = request.content
        status = sent.get("status", 200)
        return httpx.Response(status, json={"words": [_w("കാരുണ്യ", 0, 1)]} if status == 200 else {"detail": "no"})

    real = httpx.AsyncClient
    monkeypatch.setattr(scribe_stt.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    segs = asyncio.run(scribe_stt.transcribe(str(wav), ["ml"]))
    assert sent["url"].endswith("/v1/speech-to-text") and sent["key"] == "k"
    assert b"scribe_v1" in sent["body"] and b"word" in sent["body"]
    assert [s.lang for s in segs] == ["ml"]
    for status, phrase in ((401, "no Speech-to-Text"), (402, "no credits"), (413, "too large"), (500, r"failed \(500\)")):
        sent["status"] = status
        with pytest.raises(RuntimeError, match=phrase):
            asyncio.run(scribe_stt.transcribe(str(wav)))


def test_route_passes_engine_and_model_and_validates(client, tiny_video, monkeypatch):
    import server.project_routes as pr
    seen = []

    async def fake_duration(path): return 10.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    def fake(name):
        async def run(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
            seen.append((name, model))
            return [TranscriptSegment(id="x", start_s=0, end_s=2, source_text="x", lang="ml")]
        return run
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake("whisper"))
    monkeypatch.setattr(pr.scribe_stt, "transcribe", fake("scribe"))
    pid = _project_with_video(client, tiny_video)

    client.post(f"/api/projects/{pid}/transcribe", json={"engine": "whisper", "model": "medium"})
    a = client.get(f"/api/projects/{pid}/analysis").json()
    assert (a["engine"], a["model"]) == ("whisper", "medium")
    client.post(f"/api/projects/{pid}/transcribe", json={"engine": "elevenlabs"})
    a = client.get(f"/api/projects/{pid}/analysis").json()
    assert (a["engine"], a["model"]) == ("elevenlabs", None)
    assert seen == [("whisper", "medium"), ("scribe", None)]

    assert client.post(f"/api/projects/{pid}/transcribe", json={"model": "huge"}).status_code == 400
    assert client.post(f"/api/projects/{pid}/transcribe", json={"engine": "bing"}).status_code == 400


def test_whisper_model_size_reaches_the_loader(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 5, dtype="int16").tobytes())
    names = []
    monkeypatch.setattr(w, "_load_model", lambda name=None: names.append(name) or type(
        "M", (), {"detect_language": lambda s, c: ("ml", 1.0, [("ml", 1.0)])})())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [{"start": 0, "end": 32000}])
    w._transcribe_blocking(str(wav), None, with_text=False, model_name="medium")
    assert names == ["medium"]


def test_unsure_short_windows_use_the_surrounding_audio():
    from server.services.whisper_stt import pick_scores
    allowed = ["ml", "en", "ar"]
    junk = {"ur": 0.16, "pa": 0.16, "en": 0.09, "ar": 0.1, "ml": 0.05}   # 2 s of Malayalam, nothing clear
    context = {"ml": 0.95, "kn": 0.01}
    assert pick_scores(junk, context, allowed) is context
    clear = {"ar": 0.92, "ml": 0.02}                                      # a real Arabic phrase keeps its label
    assert pick_scores(clear, context, allowed) is clear
    assert pick_scores({"ar": 0.2, "ml": 0.01}, context, allowed) is context  # clear-cut but too weak overall


def test_short_unsure_window_is_labelled_from_context(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 20, dtype="int16").tobytes())

    class Fake:
        def detect_language(self, chunk):
            if len(chunk) < 16000 * 3:   # the 2 s window alone: noise where Arabic edges Malayalam
                return "ur", 0.16, [("ur", 0.16), ("ar", 0.1), ("ml", 0.05)]
            return "ml", 0.95, [("ml", 0.95), ("ar", 0.02)]

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [{"start": 16000 * 8, "end": 16000 * 10}])
    segs = w._transcribe_blocking(str(wav), ["ml", "en", "ar"], with_text=False)
    assert [s.lang for s in segs] == ["ml"]


def _runs(spec):
    out, t = [], 0.0
    for lang, secs in spec:
        out.append(TranscriptSegment(id=f"s{len(out)}", start_s=t, end_s=t + secs, lang=lang))
        t += secs + 0.1
    return out


def test_short_arabic_inside_malayalam_becomes_malayalam():
    segs = _runs([("ml", 20), ("ar", 3), ("ml", 15), ("ar", 20), ("ml", 10)])
    got = langdetect.absorb_short_runs(segs, 5)
    assert [s.lang for s in got] == ["ml", "ml", "ml", "ar", "ml"]  # the 20 s Arabic block stays
    assert [r["lang"] for r in langdetect.build_ranges(got)] == ["ml", "ar", "ml"]


def test_short_runs_at_the_edges_or_between_different_languages_stay():
    assert [s.lang for s in langdetect.absorb_short_runs(_runs([("ar", 2), ("ml", 20)]), 5)] == ["ar", "ml"]
    assert [s.lang for s in langdetect.absorb_short_runs(_runs([("ml", 20), ("ar", 2)]), 5)] == ["ml", "ar"]
    assert [s.lang for s in langdetect.absorb_short_runs(_runs([("ml", 20), ("ar", 2), ("en", 20)]), 5)] == ["ml", "ar", "en"]


def test_absorbing_chains_and_zero_turns_it_off():
    # two short blips in a row: one goes first, then the merged block is judged again
    segs = _runs([("ml", 20), ("ar", 2), ("en", 2), ("ml", 20)])
    assert langdetect.absorb_short_runs(segs, 5) and {s.lang for s in segs} == {"ml"}
    off = _runs([("ml", 20), ("ar", 2), ("ml", 20)])
    langdetect.absorb_short_runs(off, 0)
    assert [s.lang for s in off] == ["ml", "ar", "ml"]


def test_route_applies_min_run_and_validates(client, tiny_video, monkeypatch):
    import server.project_routes as pr

    async def fake_duration(path): return 60.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        return _runs([("ml", 20), ("ar", 3), ("ml", 20)])
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)
    pid = _project_with_video(client, tiny_video)

    client.post(f"/api/projects/{pid}/transcribe", json={"min_run": 5})
    a = client.get(f"/api/projects/{pid}/analysis").json()
    assert [r["lang"] for r in a["ranges"]] == ["ml"] and a["min_run"] == 5
    client.post(f"/api/projects/{pid}/transcribe", json={"min_run": 0})
    assert [r["lang"] for r in client.get(f"/api/projects/{pid}/analysis").json()["ranges"]] == ["ml", "ar", "ml"]
    client.post(f"/api/projects/{pid}/transcribe")  # default: on
    assert [r["lang"] for r in client.get(f"/api/projects/{pid}/analysis").json()["ranges"]] == ["ml"]
    assert client.post(f"/api/projects/{pid}/transcribe", json={"min_run": 99}).status_code == 400


# ---- confidence and the project list summary --------------------------------

def test_confidence_flags_garbage():
    from server.services.whisper_stt import segment_confidence as conf
    import math
    assert conf(math.log(0.9), 1.2, "കാരുണ്യവാനായ", "ml") == pytest.approx(0.9, abs=0.01)
    assert conf(math.log(0.9), 3.1, "കാരുണ്യവാനായ", "ml") == 0.2        # repetitive output
    assert conf(math.log(0.9), 1.2, "महताया अनिग्रह", "ml") == 0.2        # Devanagari for a Malayalam label
    assert conf(math.log(0.9), 1.2, "hello there", "en") == pytest.approx(0.9, abs=0.01)
    assert conf(None, None, "x", "en") == 0.5                             # model gave nothing


def test_scribe_confidence_from_word_logprobs():
    from server.services.scribe_stt import group_words
    import math
    words = [{**_w("hello", 0, 1), "logprob": math.log(0.8)}, {**_w("world", 1, 2), "logprob": math.log(0.6)}]
    assert group_words(words)[0].confidence == pytest.approx(0.7, abs=0.01)
    assert group_words([_w("hello", 0, 1)])[0].confidence is None


def test_whisper_segments_carry_confidence(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 5, dtype="int16").tobytes())

    class Part:
        start, end, text, avg_logprob, compression_ratio = 0.0, 1.0, "महताया", -0.1, 1.0

    class Fake:
        def detect_language(self, chunk): return "ml", 1.0, [("ml", 1.0)]
        def transcribe(self, chunk, language=None, **kw): return [Part()], None

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [{"start": 0, "end": 32000}])
    seg = w._transcribe_blocking(str(wav), None)[0]
    assert seg.lang == "ml" and seg.confidence == 0.2


def test_project_list_shows_transcript_and_dub_state(client, tiny_video, monkeypatch):
    import server.project_routes as pr
    pid = _project_with_video(client, tiny_video)
    p = client.get(f"/api/projects/{pid}").json()
    assert (p["transcript_status"], p["dub_status"], p["dub_langs"]) == ("none", "none", [])

    import server.db as db
    db.update_project(pid, analysis={"status": "done", "engine": "elevenlabs", "ranges": [
        {"lang": "ml", "start": 0, "end": 30}, {"lang": "ar", "start": 30, "end": 40}, {"lang": "ml", "start": 40, "end": 50}]})
    p = client.get("/api/projects").json()[0]
    assert (p["transcript_status"], p["transcript_engine"], p["transcript_langs"]) == ("done", "elevenlabs", ["ml", "ar"])

    from server.models import Job, JobStatus, LanguageOutput, LanguageOutputStatus
    from server.services import pipeline
    job = Job(id="j1", status=JobStatus.COMPLETED, outputs=[
        LanguageOutput(lang="en", status=LanguageOutputStatus.COMPLETED, output_path="/x"),
        LanguageOutput(lang="hi", status=LanguageOutputStatus.FAILED)])
    pipeline._jobs["j1"] = job
    db.update_project(pid, last_job_id="j1")
    p = client.get(f"/api/projects/{pid}").json()
    assert (p["dub_status"], p["dub_langs"]) == ("completed", ["en"])
    job.status = JobStatus.DUBBING
    assert client.get(f"/api/projects/{pid}").json()["dub_status"] == "running"
    job.status = JobStatus.AWAITING_APPROVAL
    assert client.get(f"/api/projects/{pid}").json()["dub_status"] == "awaiting_approval"


def test_layout_edit_moves_boundaries_and_regroups_segments(client, tiny_video):
    pid = _project_with_video(client, tiny_video)
    client.post(f"/api/projects/{pid}/analysis/import", json={"segments": DUBBING_SEGMENTS})
    a = client.get(f"/api/projects/{pid}/analysis").json()
    dur = a["duration"]
    assert [r["lang"] for r in a["ranges"]] == ["ar", "ml"]
    # move the boundary from ~17 s to 26 s (so the Malayalam "m1" segment at 24.5-25.64 is Arabic now)
    new = [{"start": 0, "end": 26, "lang": "ar", "selected": True},
           {"start": 26, "end": dur, "lang": "ml", "selected": False}]
    r = client.put(f"/api/projects/{pid}/analysis/layout", json=new)
    assert r.status_code == 200
    a = r.json()
    assert [(x["id"], x["lang"], x["start"], x["end"], x["selected"]) for x in a["ranges"]] == [
        ("r0", "ar", 0, 26, True), ("r1", "ml", 26, dur, False)]
    assert a["ranges"][0]["segment_ids"] == ["a1", "a2", "m1"]
    assert {s["id"]: s["lang"] for s in a["segments"]} == {"a1": "ar", "a2": "ar", "m1": "ar", "m2": "ml"}
    assert client.get(f"/api/projects/{pid}/analysis").json()["ranges"][1]["selected"] is False  # saved


def test_layout_edit_split_and_validation(client, tiny_video):
    pid = _project_with_video(client, tiny_video)
    assert client.put(f"/api/projects/{pid}/analysis/layout", json=[]).status_code == 409  # nothing yet
    client.post(f"/api/projects/{pid}/analysis/import", json={"segments": DUBBING_SEGMENTS})
    dur = client.get(f"/api/projects/{pid}/analysis").json()["duration"]
    put = lambda body: client.put(f"/api/projects/{pid}/analysis/layout", json=body)
    split = [{"start": 0, "end": 10, "lang": "ar"}, {"start": 10, "end": 20, "lang": "ml"}, {"start": 20, "end": dur, "lang": "ar"}]
    assert put(split).status_code == 200
    assert put([]).status_code == 400
    assert put([{"start": 0, "end": 10, "lang": "ar"}, {"start": 9, "end": dur, "lang": "ml"}]).status_code == 400   # overlap
    assert put([{"start": 0, "end": 0.1, "lang": "ar"}]).status_code == 400                                          # too short
    assert put([{"start": 0, "end": dur + 100, "lang": "ar"}]).status_code == 400                                    # past the video
    assert put([{"start": 0, "end": 10, "lang": " "}]).status_code == 400
    assert [r["lang"] for r in client.get(f"/api/projects/{pid}/analysis").json()["ranges"]] == ["ar", "ml", "ar"]   # bad ones changed nothing
