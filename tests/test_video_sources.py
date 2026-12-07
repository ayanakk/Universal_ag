import asyncio
import importlib
import io
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server.models import TranscriptSegment


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects"))
    import server.paths, server.db
    importlib.reload(server.paths); importlib.reload(server.db)
    import server.services.pipeline, server.routes, server.project_routes, server.main
    for m in (server.services.pipeline, server.routes, server.project_routes, server.main):
        importlib.reload(m)
    return TestClient(server.main.app), server.project_routes, server.db, tmp_path


def _duration(path):
    out = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
                         capture_output=True, check=True).stdout
    return float(json.loads(out)["format"]["duration"])


def _new(c):
    return c.post("/api/projects", json={"name": "P"}).json()["id"]


def _upload(c, pid, video, name="clip.mp4", **fields):
    return c.post(f"/api/projects/{pid}/video", files={"video": (name, io.BytesIO(video), "video/mp4")}, data=fields)


# ---- upload (with a part of the video) ------------------------------------------

def test_upload_saves_the_whole_video_by_default(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    r = _upload(c, pid, tiny_video)
    assert r.status_code == 200 and r.json()["has_video"]
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(10, abs=0.3)


def test_upload_can_save_only_a_part(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    r = _upload(c, pid, tiny_video, start="2", end="6")
    assert r.status_code == 200, r.text
    p = db.get_project(pid)
    assert _duration(p["video_path"]) == pytest.approx(4, abs=0.4)
    assert p["video_size"] == os.path.getsize(p["video_path"])
    # only one file kept, no temp leftovers
    assert sorted(os.listdir(tmp / "projects" / pid)) == ["source.mp4"]


def test_upload_end_only_and_end_past_the_video(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    assert _upload(c, pid, tiny_video, end="3").status_code == 200
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(3, abs=0.4)
    # end beyond the length behaves as "to the end"
    assert _upload(c, pid, tiny_video, start="4", end="999").status_code == 200
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(6, abs=0.4)


@pytest.mark.parametrize("fields,msg", [
    ({"start": "-1"}, "0 or more"),
    ({"start": "5", "end": "5"}, "after start"),
    ({"start": "9.99"}, "before the end"),
    ({"start": "3", "end": "3.2"}, "too short"),
])
def test_upload_rejects_bad_ranges_and_keeps_the_old_video(app, tiny_video, fields, msg):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    before = db.get_project(pid)["video_path"], os.path.getsize(db.get_project(pid)["video_path"])
    r = _upload(c, pid, tiny_video, **fields)
    assert r.status_code == 400 and msg in r.json()["error"]
    after = db.get_project(pid)["video_path"]
    assert (after, os.path.getsize(after)) == before
    assert sorted(os.listdir(tmp / "projects" / pid)) == ["source.mp4"]


def test_upload_rejects_a_file_that_is_not_a_video(app):
    c, pr, db, tmp = app
    pid = _new(c)
    r = _upload(c, pid, b"this is not a video")
    assert r.status_code == 400 and "video" in r.json()["error"]
    assert db.get_project(pid)["video_path"] is None


def test_changing_the_video_clears_the_transcript_and_dub_range(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    c.post(f"/api/projects/{pid}/analysis/import", json=[{"start_s": 0, "end_s": 1, "text": "بسم الله"}])
    c.patch(f"/api/projects/{pid}", json={"start_time": 1, "end_time": 3})
    r = _upload(c, pid, tiny_video, start="1", end="5")
    assert r.json()["start_time"] is None and r.json()["end_time"] is None
    assert c.get(f"/api/projects/{pid}/analysis").json() == {"status": "none"}


# ---- video from a link ----------------------------------------------------------

seen: list = []


def _fake_download(tiny_video, tmp_path, title="My clip"):
    def fake(url, out_dir, height=None, should_stop=None):
        seen.append(height)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "url_source.mp4")
        open(path, "wb").write(tiny_video)
        return SimpleNamespace(path=path, title=title, duration=10.0, platform="Test")
    return fake


def test_video_from_url_is_saved_in_the_project(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    monkeypatch.setattr(pr, "download_video", _fake_download(tiny_video, tmp))
    pid = _new(c)
    r = c.post(f"/api/projects/{pid}/video/url", json={"url": "https://example.com/v"})
    assert r.status_code == 200, r.text
    p = db.get_project(pid)
    assert p["source_url"] == "https://example.com/v" and p["video_filename"] == "My clip.mp4"
    assert os.path.dirname(p["video_path"]) == str(tmp / "projects" / pid)
    assert _duration(p["video_path"]) == pytest.approx(10, abs=0.3)
    assert sorted(os.listdir(tmp / "projects" / pid)) == ["source.mp4"]  # download dir cleaned up


def test_video_from_url_can_save_only_a_part(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    monkeypatch.setattr(pr, "download_video", _fake_download(tiny_video, tmp))
    pid = _new(c)
    r = c.post(f"/api/projects/{pid}/video/url", json={"url": "https://example.com/v", "start": 1, "end": 4})
    assert r.status_code == 200
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(3, abs=0.4)


def test_video_from_url_errors(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    pid = _new(c)
    for bad in ("", "  ", "ftp://x/y", "/etc/passwd", "file:///etc/passwd"):
        r = c.post(f"/api/projects/{pid}/video/url", json={"url": bad})
        assert r.status_code == 400 and "http" in r.json()["error"], bad

    def boom(url, out, height=None, should_stop=None):
        raise RuntimeError("Could not fetch video info — the URL may be invalid")
    monkeypatch.setattr(pr, "download_video", boom)
    r = c.post(f"/api/projects/{pid}/video/url", json={"url": "https://example.com/v"})
    assert r.status_code == 400 and "invalid" in r.json()["error"]
    assert db.get_project(pid)["video_path"] is None
    assert c.post("/api/projects/nope/video/url", json={"url": "https://x.com"}).status_code == 404


def test_replacing_an_uploaded_video_with_a_url_one_swaps_the_file(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    monkeypatch.setattr(pr, "download_video", _fake_download(tiny_video, tmp))
    pid = _new(c)
    _upload(c, pid, tiny_video, name="a.mov")
    assert db.get_project(pid)["video_path"].endswith("source.mov")
    c.post(f"/api/projects/{pid}/video/url", json={"url": "https://example.com/v"})
    assert sorted(os.listdir(tmp / "projects" / pid)) == ["source.mp4"]


# ---- trim the saved video -----------------------------------------------------------

def test_trim_saved_video(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    c.post(f"/api/projects/{pid}/analysis/import", json=[{"start_s": 0, "end_s": 1, "text": "بسم الله"}])
    r = c.post(f"/api/projects/{pid}/video/trim", json={"start": 3, "end": 8})
    assert r.status_code == 200, r.text
    p = db.get_project(pid)
    assert _duration(p["video_path"]) == pytest.approx(5, abs=0.4)
    assert r.json()["video_size"] == os.path.getsize(p["video_path"])
    assert p["video_filename"] == "clip.mp4"
    assert c.get(f"/api/projects/{pid}/analysis").json() == {"status": "none"}  # timeline changed
    assert sorted(os.listdir(tmp / "projects" / pid)) == ["source.mp4"]
    # trimming again works on the already-trimmed video
    assert c.post(f"/api/projects/{pid}/video/trim", json={"start": 1}).status_code == 200
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(4, abs=0.4)


def test_trim_errors(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    assert c.post(f"/api/projects/{pid}/video/trim", json={"start": 1}).status_code == 400  # no video
    _upload(c, pid, tiny_video)
    assert c.post(f"/api/projects/{pid}/video/trim", json={}).json()["error"].startswith("That is the whole video")
    assert c.post(f"/api/projects/{pid}/video/trim", json={"start": 0, "end": 99}).status_code == 400
    assert "after start" in c.post(f"/api/projects/{pid}/video/trim", json={"start": 5, "end": 2}).json()["error"]
    assert c.post("/api/projects/nope/video/trim", json={"start": 1}).status_code == 404
    assert _duration(db.get_project(pid)["video_path"]) == pytest.approx(10, abs=0.3)  # untouched


def test_video_cannot_change_while_a_job_runs(app, tiny_video):
    c, pr, db, tmp = app
    import server.services.pipeline as pipeline
    pid = _new(c)
    _upload(c, pid, tiny_video)
    job = pipeline.create_job("jobx", db.get_project(pid)["video_path"], app_project_id=pid)  # status: uploading
    db.update_project(pid, last_job_id="jobx")
    assert _upload(c, pid, tiny_video).status_code == 409
    assert c.post(f"/api/projects/{pid}/video/trim", json={"start": 1}).status_code == 409
    assert c.post(f"/api/projects/{pid}/video/url", json={"url": "https://x.com"}).status_code == 409


# ---- cancel transcription ----------------------------------------------------------------

DONE = {"status": "done", "source": "whisper", "duration": 5.0, "segments": [], "ranges": [], "updated_at": "t"}


def test_cancel_restores_the_previous_transcript(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    pr._runs[pid] = "run1"
    db.update_project(pid, analysis={"status": "running", "previous": DONE, "updated_at": "t"})
    r = c.post(f"/api/projects/{pid}/transcribe/cancel")
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert pid not in pr._runs
    assert c.get(f"/api/projects/{pid}/analysis").json()["status"] == "done"


def test_cancel_with_nothing_before_goes_back_to_none_and_is_idempotent(app, tiny_video):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    pr._runs[pid] = "run1"
    db.update_project(pid, analysis={"status": "running", "previous": None})
    assert c.post(f"/api/projects/{pid}/transcribe/cancel").json() == {"status": "none"}
    assert c.post(f"/api/projects/{pid}/transcribe/cancel").json() == {"status": "none"}  # nothing running
    assert c.post("/api/projects/nope/transcribe/cancel").status_code == 404
    db.update_project(pid, analysis=DONE)
    assert c.post(f"/api/projects/{pid}/transcribe/cancel").json()["status"] == "done"  # never touches a finished one


def test_a_cancelled_run_cannot_overwrite_later_state(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    pid = _new(c)
    _upload(c, pid, tiny_video)
    started = []

    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        started.append(should_stop() if should_stop else None)
        return [TranscriptSegment(id="x", start_s=0, end_s=1, source_text="بسم الله", lang="ar")]
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)

    # A run that was cancelled (no longer the current one) finishes late: result dropped.
    db.update_project(pid, analysis=None)
    asyncio.run(pr._run_transcribe(pid, "stale-run"))
    assert c.get(f"/api/projects/{pid}/analysis").json() == {"status": "none"}
    assert not [f for f in os.listdir(tmp / "projects" / pid) if f.startswith("audio_")]  # temp wav removed

    # The current run saves normally.
    pr._runs[pid] = "live"
    asyncio.run(pr._run_transcribe(pid, "live"))
    assert c.get(f"/api/projects/{pid}/analysis").json()["status"] == "done"
    assert started == [False]  # the stale run never started Whisper; the live one ran and was not told to stop


def test_whisper_stops_between_chunks_when_asked(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 60, dtype="int16").tobytes())

    seen = []

    class Part:
        start, end, text = 0.0, 1.0, "x"

    class Fake:
        def detect_language(self, chunk): return "en", 0.9, [("en", 0.9)]
        def transcribe(self, chunk, language=None, **kw):
            seen.append(1); return [Part()], None

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [
        {"start": 16000 * s, "end": 16000 * (s + 2)} for s in (1, 10, 20, 30, 40)])
    with pytest.raises(w.TranscribeCancelled):
        w._transcribe_blocking(str(wav), None, should_stop=lambda: len(seen) >= 2)
    assert len(seen) == 2  # stopped before the third chunk


def test_link_download_passes_the_chosen_height(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    seen.clear()
    monkeypatch.setattr(pr, "download_video", _fake_download(tiny_video, tmp))
    pid = _new(c)
    r = c.post(f"/api/projects/{pid}/video/url", json={"url": "https://example.com/v", "height": 480})
    assert r.status_code == 200 and seen == [480]


def test_link_info_route(app, monkeypatch):
    from server.services.ytdlp import VideoInfo
    c, pr, db, tmp = app
    monkeypatch.setattr(pr, "get_video_info", lambda url: VideoInfo(
        "T", 93.0, "Test", [{"height": 720, "size": 5_000_000}, {"height": 360, "size": None}]))
    pid = _new(c)
    r = c.post(f"/api/projects/{pid}/video/url/info", json={"url": "https://example.com/v"})
    assert r.status_code == 200 and r.json()["duration"] == 93.0
    assert [q["height"] for q in r.json()["qualities"]] == [720, 360]
    assert c.post(f"/api/projects/{pid}/video/url/info", json={"url": "ftp://x"}).status_code == 400
    assert c.post("/api/projects/nope/video/url/info", json={"url": "https://x"}).status_code == 404

    def boom(url):
        raise RuntimeError("Could not fetch video info")
    monkeypatch.setattr(pr, "get_video_info", boom)
    r = c.post(f"/api/projects/{pid}/video/url/info", json={"url": "https://example.com/v"})
    assert r.status_code == 400 and "Could not fetch" in r.json()["error"]


def test_parse_info_lists_heights_with_audio_added_to_video_only_streams():
    from server.services.ytdlp import parse_info
    got = parse_info({"title": "X", "duration": 5, "extractor_key": "Y", "formats": [
        {"height": None, "vcodec": "none", "acodec": "opus", "filesize": 1000},
        {"height": 720, "vcodec": "avc1", "acodec": "none", "filesize": 9000},
        {"height": 720, "vcodec": "vp9", "acodec": "none", "filesize": 7000},
        {"height": 360, "vcodec": "avc1", "acodec": "mp4a", "filesize_approx": 3000},
        {"height": 144, "vcodec": "avc1", "acodec": "none"},
    ]})
    assert got.qualities == [
        {"height": 720, "size": 10000}, {"height": 360, "size": 3000}, {"height": 144, "size": 1000}]


def test_download_stops_when_asked(tmp_path):
    """A slow direct link is abandoned as soon as should_stop turns true."""
    import http.server, threading, time
    from server.services.ytdlp import DownloadCancelled, download_video

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(50_000_000))
            self.end_headers()
            try:
                for _ in range(500):
                    self.wfile.write(b"\0" * 100_000)
                    time.sleep(0.05)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t0 = time.time()
    try:
        with pytest.raises(DownloadCancelled):
            download_video(f"http://127.0.0.1:{srv.server_port}/v.mp4", str(tmp_path / "dl"),
                           should_stop=lambda: time.time() - t0 > 1)
    finally:
        srv.shutdown()
    assert time.time() - t0 < 10


def test_whisper_reports_progress_and_remaining_time(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import faster_whisper.vad as vad
    from server.services import whisper_stt as w

    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(np.zeros(16000 * 60, dtype="int16").tobytes())

    class Part:
        start, end, text = 0.0, 1.0, "x"

    class Fake:
        def detect_language(self, chunk): return "en", 0.9, [("en", 0.9)]
        def transcribe(self, chunk, language=None, **kw): return [Part()], None

    monkeypatch.setattr(w, "_load_model", lambda name=None: Fake())
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a, o=None: [
        {"start": 16000 * s, "end": 16000 * (s + 2)} for s in (1, 10, 20, 30)])
    got = []
    w._transcribe_blocking(str(wav), None, on_progress=lambda d, t, e: got.append((d, t, e)))
    assert got[0] == (0.0, 8.0, None)  # total counts speech seconds
    assert [g[0] for g in got] == [0.0, 2.0, 4.0, 6.0, 8.0]
    assert got[1][2] is not None and got[-1][2] == 0  # nothing left at the end


def test_progress_is_saved_while_running(app, tiny_video, monkeypatch):
    c, pr, db, tmp = app
    pid = _new(c)
    assert _upload(c, pid, tiny_video).status_code == 200

    async def fake_duration(path): return 10.0
    async def fake_extract(video, out):
        open(out, "wb").write(b"wav"); return out
    seen = {}

    async def fake_whisper(wav, allowed_langs=None, should_stop=None, on_progress=None, with_text=True, model=None):
        on_progress(5.0, 20.0, 15.4)
        a = db.get_project(pid)["analysis"]
        seen.update(a["progress"], status=a["status"], prev="previous" in a)
        return [TranscriptSegment(id="x", start_s=0, end_s=2, source_text="hi", lang="en")]
    monkeypatch.setattr(pr, "get_video_duration", fake_duration)
    monkeypatch.setattr(pr, "extract_audio_wav", fake_extract)
    monkeypatch.setattr(pr.whisper_stt, "transcribe", fake_whisper)
    assert c.post(f"/api/projects/{pid}/transcribe").status_code == 200
    assert seen == {"done": 5.0, "total": 20.0, "eta_s": 15, "status": "running", "prev": True}
    assert "progress" not in c.get(f"/api/projects/{pid}/analysis").json()  # finished result is clean
