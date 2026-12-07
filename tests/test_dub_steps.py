"""Translate -> Dub -> Export as saved steps, with every external service mocked."""
import asyncio
import io
import shutil
import time

import pytest

from server.models import JobStatus
from tests.test_dub_ranges import _dominant_hz, _duration, _tone, _video, client, env  # noqa: F401


def _wait(pred, secs=15):
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


SEGS = [
    {"id": "a", "start_s": 1, "end_s": 4, "source_text": "one", "lang": "ml", "confidence": 0.9},
    {"id": "b", "start_s": 5, "end_s": 9, "source_text": "two", "lang": "ml", "confidence": 0.9},
    {"id": "c", "start_s": 10, "end_s": 14, "source_text": "three", "lang": "ml", "confidence": 0.9},
    {"id": "d", "start_s": 20, "end_s": 24, "source_text": "four", "lang": "ar", "confidence": 0.9},
]
RANGES = [
    {"id": "r0", "lang": "ml", "start": 0, "end": 16, "segment_ids": [], "selected": True},
    {"id": "r1", "lang": "ar", "start": 16, "end": 30, "segment_ids": [], "selected": False},
]


class Fakes:
    def __init__(self):
        self.translated, self.cloned, self.deleted, self.spoken = [], 0, [], []


@pytest.fixture()
def steps(client, monkeypatch, tmp_path):  # noqa: F811
    c, pr = client
    import server.db as db
    import server.services.dubsteps as dubsteps
    import server.services.pipeline as pl

    import asyncio
    import threading
    import server.dub_routes as dr
    import server.routes as routes

    # The test client runs a request's background task before it answers, and the job waits for
    # approval, so run jobs on one long-lived loop in a thread, as the real server does.
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def schedule(job_id):
        asyncio.run_coroutine_threadsafe(pl.run_pipeline(job_id), loop)

    monkeypatch.setattr(dr, "run_pipeline", schedule)
    monkeypatch.setattr(pr, "run_pipeline", schedule)
    monkeypatch.setattr(routes, "approve_job", lambda jid: loop.call_soon_threadsafe(pl.approve_job, jid))

    f = Fakes()
    src = str(tmp_path / "v.mp4")
    _video(src, 30)
    pid = c.post("/api/projects", json={"name": "P", "target_langs": ["en"]}).json()["id"]
    c.post(f"/api/projects/{pid}/video", files={"video": ("v.mp4", io.BytesIO(open(src, "rb").read()), "video/mp4")})
    db.update_project(pid, dubbing_model="tts", voice_consent=True, source_lang="ml",
                      analysis={"status": "done", "segments": SEGS, "ranges": RANGES, "duration": 30})

    async def tr(texts, source, target):
        f.translated.extend(texts)
        return [f"{target}:{t}" for t in texts]

    async def credits(): return None
    async def clone(sample, name):
        f.cloned += 1
        return "V1"
    async def delete(v): f.deleted.append(v)
    async def speak(voice, text, model, path, prev=None, nxt=None):
        f.spoken.append(text)
        _tone(path + ".wav", 1000, 1.0)
        shutil.move(path + ".wav", path)
        return path

    monkeypatch.setattr(dubsteps.translator, "translate", tr)
    monkeypatch.setattr(pl, "_fetch_credits_remaining", credits)
    monkeypatch.setattr(pl.tts_dub, "clone_voice", clone)
    monkeypatch.setattr(pl.tts_dub, "delete_voice", delete)
    monkeypatch.setattr(pl.tts_dub, "speak", speak)
    monkeypatch.setattr(pl, "_RETRY_PAUSE_S", 0)
    return c, pid, f, pl


def _translate(c, pid):
    assert c.post(f"/api/projects/{pid}/dub/translate").status_code == 200
    assert _wait(lambda: c.get(f"/api/projects/{pid}/dub").json()["status"] == "idle"
                 and c.get(f"/api/projects/{pid}/dub").json()["langs"])


def _speak(c, pid, pl, approve=True):
    r = c.post(f"/api/projects/{pid}/dub/speak")
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    if approve:
        assert _wait(lambda: c.get(f"/api/status/{job_id}").json()["status"] == "awaiting_approval")
        c.post(f"/api/approve/{job_id}")
    assert _wait(lambda: c.get(f"/api/status/{job_id}").json()["status"] in ("completed", "failed", "cancelled"))
    return job_id


def test_translate_saves_only_ticked_lines_and_costs_nothing_on_elevenlabs(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    en = c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]
    assert en["stage"] == "translated" and en["stale"] is False
    assert [(l["id"], l["text"], l["status"]) for l in en["lines"]] == [
        ("a", "en:one", "text"), ("b", "en:two", "text"), ("c", "en:three", "text")]  # Arabic range unticked
    assert f.cloned == 0 and f.spoken == []


def test_editing_survives_retranslate_and_marks_stale(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    assert c.put(f"/api/projects/{pid}/dub/en/lines/b", json={"text": "my own wording"}).status_code == 200
    # tick the Arabic range: the timeline changed since translating
    import server.db as db
    a = db.get_project(pid)["analysis"]
    a["ranges"][1]["selected"] = True
    db.update_project(pid, analysis=a)
    assert c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]["stale"] is True
    f.translated.clear()
    _translate(c, pid)
    en = c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]
    assert f.translated == ["four"]                       # only the new line is translated again
    assert {l["id"]: l["text"] for l in en["lines"]}["b"] == "my own wording"
    assert en["stale"] is False


def test_dub_speaks_all_lines_once_and_deletes_the_voice(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    _speak(c, pid, pl)
    assert f.cloned == 1 and f.deleted == ["V1"] and len(f.spoken) == 3
    en = c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]
    assert en["stage"] == "dubbed" and {l["status"] for l in en["lines"]} == {"ready"}
    assert c.get(f"/api/projects/{pid}/dub/en/lines/a/audio").status_code == 200
    # nothing left to speak: a second Dub is refused by the job, not billed
    job_id = c.post(f"/api/projects/{pid}/dub/speak").json()["job_id"]
    assert _wait(lambda: c.get(f"/api/status/{job_id}").json()["status"] == "failed")
    assert f.cloned == 1


def test_regenerate_only_the_edited_line(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    _speak(c, pid, pl)
    f.spoken.clear()
    c.put(f"/api/projects/{pid}/dub/en/lines/b", json={"text": "new words"})
    assert c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]["lines"][1]["status"] == "edited"
    r = c.post(f"/api/projects/{pid}/dub/en/lines/b/regenerate")
    assert r.status_code == 200
    jid = r.json()["job_id"]
    assert _wait(lambda: c.get(f"/api/status/{jid}").json()["status"] == "completed")  # no approval pause
    assert f.spoken == ["new words"]
    assert c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]["lines"][1]["status"] == "ready"
    assert f.cloned == 2 and f.deleted == ["V1", "V1"]


def test_failed_speech_still_deletes_the_voice(steps, monkeypatch):
    c, pid, f, pl = steps

    async def boom(*a, **k): raise RuntimeError("tts down")
    monkeypatch.setattr(pl.tts_dub, "speak", boom)
    _translate(c, pid)
    jid = _speak(c, pid, pl)
    assert c.get(f"/api/status/{jid}").json()["status"] == "failed"
    assert f.deleted == ["V1"]


def test_export_builds_a_full_length_dubbed_video(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    _speak(c, pid, pl)
    r = c.post(f"/api/projects/{pid}/dub/en/export", json={"format": "video", "subtitles": True})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["files"]) == ["srt", "video", "vtt"]
    out = c.get(f"/api/projects/{pid}/dub/en/export/video")
    assert out.status_code == 200
    import server.db as db
    path = db.get_project(pid)["dub"]["langs"]["en"]["exports"]["video"]
    assert _duration(path) == pytest.approx(30.0, abs=0.5)
    assert _dominant_hz(path, 1.5, 2.5) == pytest.approx(1000, abs=30)   # a cloned line
    assert _dominant_hz(path, 17, 19) == pytest.approx(300, abs=30)      # original, unticked
    assert _dominant_hz(path, 25, 28) == pytest.approx(300, abs=30)
    assert "en:one" in c.get(f"/api/projects/{pid}/dub/en/export/srt").text


def test_export_before_dubbing_is_refused_clearly(steps):
    c, pid, f, pl = steps
    _translate(c, pid)
    r = c.post(f"/api/projects/{pid}/dub/en/export")
    assert r.status_code == 400 and "Dub step" in r.json()["error"]


def test_voice_method_is_not_a_one_click_convert(steps):
    c, pid, f, pl = steps
    r = c.post(f"/api/projects/{pid}/convert")
    assert r.status_code == 400 and "Translate" in r.json()["error"]


def test_provider_dub_is_kept_for_export(steps, monkeypatch, tmp_path):
    """v1/v2: the job stops before the mux and saves the dubbed track; Export finishes it."""
    c, pid, f, pl = steps
    import server.db as db
    db.update_project(pid, dubbing_model="v1")
    src = db.get_project(pid)["video_path"]

    async def fake_fetch_v1(job, out, lang_dir, upload_path, estimate_s, on_progress):
        track = f"{lang_dir}/dub.wav"
        _tone(track, 1000, 30)
        from server.models import TranscriptSegment
        return track, [TranscriptSegment(id="a", start_s=1, end_s=3, source_text="x", translation="X")]

    async def credits(): return None
    monkeypatch.setattr(pl, "_fetch_v1", fake_fetch_v1)
    r = c.post(f"/api/projects/{pid}/convert")
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    assert _wait(lambda: c.get(f"/api/status/{jid}").json()["status"] == "awaiting_approval")
    c.post(f"/api/approve/{jid}")
    assert _wait(lambda: c.get(f"/api/status/{jid}").json()["status"] in ("completed", "failed"))
    assert c.get(f"/api/status/{jid}").json()["status"] == "completed"
    en = c.get(f"/api/projects/{pid}/dub").json()["langs"]["en"]
    assert en["stage"] == "dubbed" and en["has_track"] and en["model"] == "v1"
    assert c.post(f"/api/projects/{pid}/dub/en/export", json={"format": "video"}).status_code == 200
    path = db.get_project(pid)["dub"]["langs"]["en"]["exports"]["video"]
    assert _duration(path) == pytest.approx(30.0, abs=0.5)
