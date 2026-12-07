import asyncio
import importlib
import json
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from server.models import DubRange, JobStatus, TranscriptSegment
from server.services import ranges as rng


# ---- pure helpers ------------------------------------------------------------

def test_merge_adjacent_and_usable():
    assert rng.merge_adjacent([(5, 8), (0, 2), (2.005, 4)]) == [(0, 4), (5, 8)]
    assert rng.merge_adjacent([(0, 5), (3, 4)]) == [(0, 5)]
    # slivers dropped, clamped to the video
    assert rng.usable([(0, 0.2), (1, 3), (9, 20)], duration=10) == [(1, 3), (9, 10)]
    assert rng.usable([(-5, 2)]) == [(0, 2)]


def test_clip_to_section_shifts_to_the_trimmed_timeline():
    ranges = [(0, 10), (20, 30), (40, 50)]
    assert rng.clip_to_section(ranges, 5, 45) == [(0, 5), (15, 25), (35, 40)]
    assert rng.clip_to_section(ranges, None, None) == ranges
    assert rng.clip_to_section(ranges, 12, 18) == []


def test_offsets_and_duration():
    r = [(4, 8), (12, 16.5)]
    assert rng.offsets(r) == [0.0, 4.0]
    assert rng.joined_duration(r) == 8.5


def _seg(i, a, b):
    return TranscriptSegment(id=i, start_s=a, end_s=b, source_text=i)


def test_remap_segments_back_to_original_time():
    r = [(4, 8), (12, 16)]
    out = rng.remap_segments(
        [_seg("a", 0.5, 2), _seg("b", 4.5, 6), _seg("c", 3.5, 4.5), _seg("d", 7.9, 9)], r
    )
    got = {s.id: (round(s.start_s, 3), round(s.end_s, 3)) for s in out}
    assert got["a"] == (4.5, 6.0)
    assert got["b"] == (12.5, 14.0)
    # a segment straddling the join is clamped to the range it started in
    assert got["c"] == (7.5, 8.0)
    # start inside the last range, end beyond it: clamped to the range end
    assert got["d"] == (15.9, 16.0)
    assert out[0].source_text == "a"  # other fields untouched


# ---- real ffmpeg -------------------------------------------------------------

def _tone(path, freq, secs):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={secs}", "-ar", "44100", "-ac", "1", path], check=True)


def _video(path, secs, freq=300):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc=size=160x90:rate=10:duration={secs}", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={secs}", "-shortest",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path], check=True)


def _duration(path):
    out = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
                         capture_output=True, check=True).stdout
    return float(json.loads(out)["format"]["duration"])


def _dominant_hz(path, t0, t1):
    pcm = subprocess.run(["ffmpeg", "-v", "quiet", "-i", path, "-ss", str(t0), "-t", str(t1 - t0),
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if x.size == 0 or np.abs(x).max() < 200:
        return 0.0  # silence
    spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    return float(np.argmax(spec) * 16000 / x.size)


def test_cut_and_join_and_compose_timeline(tmp_path):
    from server.services.ffmpeg_utils import compose_dub_timeline, cut_and_join

    src, dub = str(tmp_path / "src.mp4"), str(tmp_path / "dub.wav")
    _video(src, 20)            # 300 Hz throughout
    _tone(dub, 1000, 8)        # stand-in dub for the 8 s joined clip
    ranges = [(4.0, 8.0), (12.0, 16.0)]

    joined = asyncio.run(cut_and_join(src, ranges, str(tmp_path / "joined.mp4")))
    assert _duration(joined) == pytest.approx(8.0, abs=0.3)

    out = asyncio.run(compose_dub_timeline(dub, src, ranges, str(tmp_path / "t.wav")))
    assert _duration(out) == pytest.approx(20.0, abs=0.3)  # as long as the original
    # original outside the ranges, dub inside
    for t0, t1, hz in [(1, 3, 300), (5, 7, 1000), (9, 11, 300), (13, 15, 1000), (17, 19, 300)]:
        assert _dominant_hz(out, t0, t1) == pytest.approx(hz, abs=25), (t0, t1)


# ---- whole pipeline, ElevenLabs mocked ---------------------------------------

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects"))
    import server.paths, server.db
    importlib.reload(server.paths); importlib.reload(server.db)
    import server.services.pipeline as pipeline
    importlib.reload(pipeline)
    server.db.init_db()
    return pipeline, server.db


def test_pipeline_dubs_only_selected_ranges(env, tmp_path, monkeypatch):
    pipeline, db = env
    src = str(tmp_path / "full.mp4")
    _video(src, 20)
    project = db.create_project("P")
    seen = {}

    async def credits(): return 100000
    async def create_project(path, lang):
        seen["upload"] = path
        seen["upload_len"] = _duration(path)
        return SimpleNamespace(project_id="EL1")
    async def wait_project(pid, on_progress=None):
        return SimpleNamespace(duration_sec=8.0, warnings=[])
    async def create_lang(pid, lang, cloning_strength=None):
        return SimpleNamespace(language_id="L1")
    async def wait_lang(pid, lid, estimate_s=None, on_progress=None):
        return SimpleNamespace(lossless_audio_url="x", warnings=[])
    async def download(url, path):
        _tone(path, 1000, 8)
    async def transcript(pid, lid):
        return [TranscriptSegment(id="a", start_s=0.5, end_s=2.0, source_text="x", translation="X"),
                TranscriptSegment(id="b", start_s=4.5, end_s=6.0, source_text="y", translation="Y")]
    for name, fn in [("_fetch_credits_remaining", credits), ("create_project", create_project),
                     ("wait_for_project", wait_project), ("create_language_target", create_lang),
                     ("wait_for_language", wait_lang), ("download_output", download),
                     ("get_target_transcript", transcript)]:
        monkeypatch.setattr(pipeline, name, fn)

    job = pipeline.create_job(
        "job1", src, target_langs=["en"], app_project_id=project["id"],
        dub_ranges=[DubRange(start=4, end=8), DubRange(start=12, end=16)],
    )

    async def main():
        task = asyncio.create_task(pipeline.run_pipeline("job1"))
        for _ in range(400):
            await asyncio.sleep(0.05)
            if job.status == JobStatus.AWAITING_APPROVAL and "job1" in pipeline._approval_events:
                break
        # the credit estimate is for the 8 selected seconds, not the 20 s video
        assert job.estimated_credits == pytest.approx(8 * 225, rel=0.1)
        pipeline.approve_job("job1")
        await task

    asyncio.run(main())

    assert job.status == JobStatus.COMPLETED, job.error
    assert seen["upload"].endswith("ranges_source.mp4")
    assert seen["upload_len"] == pytest.approx(8.0, abs=0.3)  # only the chosen seconds were uploaded

    out = job.outputs[0]
    # full-length video, original audio outside the ranges, dub inside
    assert _duration(out.output_path) == pytest.approx(20.0, abs=0.5)
    for t0, t1, hz in [(1, 3, 300), (5, 7, 1000), (9, 11, 300), (13, 15, 1000), (17, 19, 300)]:
        assert _dominant_hz(out.output_path, t0, t1) == pytest.approx(hz, abs=30), (t0, t1)
    # subtitles / transcript are back on the original timeline
    assert [(round(s.start_s, 2), round(s.end_s, 2)) for s in out.segments] == [(4.5, 6.0), (12.5, 14.0)]
    # the project's job was persisted with the ranges actually used
    assert [(r.start, r.end) for r in job.dub_ranges] == [(4.0, 8.0), (12.0, 16.0)]


def test_pipeline_fails_clearly_when_no_range_is_inside_the_video(env, tmp_path, monkeypatch):
    pipeline, db = env
    src = str(tmp_path / "short.mp4")
    _video(src, 5)
    project = db.create_project("P")
    job = pipeline.create_job("job2", src, app_project_id=project["id"],
                              dub_ranges=[DubRange(start=30, end=40)])
    asyncio.run(pipeline.run_pipeline("job2"))
    assert job.status == JobStatus.FAILED and "selected ranges" in job.error


# ---- project convert route picks up the ticked ranges ------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data2"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects2"))
    import server.paths, server.db
    importlib.reload(server.paths); importlib.reload(server.db)
    import server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main
    for m in (server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main):
        importlib.reload(m)
    from fastapi.testclient import TestClient
    return TestClient(server.main.app), server.project_routes


MIXED = [
    {"id": "a", "start_s": 0, "end_s": 4, "source_text": "بسم الله الرحمن"},
    {"id": "m", "start_s": 6, "end_s": 10, "source_text": "കാരുണ്യവാനായ"},
]


def _ready_project(client, pr, monkeypatch, video):
    import io
    ran = []
    async def fake_run(job_id): ran.append(job_id)
    monkeypatch.setattr(pr, "run_pipeline", fake_run)
    c = client
    pid = c.post("/api/projects", json={"name": "P"}).json()["id"]
    c.post(f"/api/projects/{pid}/video", files={"video": ("c.mp4", io.BytesIO(video), "video/mp4")})
    c.post(f"/api/projects/{pid}/analysis/import", json=MIXED)
    return pid, ran


def test_convert_with_a_subset_dubs_only_those_ranges(client, monkeypatch, tiny_video):
    c, pr = client
    pid, ran = _ready_project(c, pr, monkeypatch, tiny_video)
    c.put(f"/api/projects/{pid}/analysis/ranges", json=[{"id": "r0", "selected": False}])  # skip Arabic
    r = c.post(f"/api/projects/{pid}/convert")
    assert r.status_code == 200
    job = pr.get_job(r.json()["job_id"])
    assert [(d.lang, round(d.start, 2), round(d.end, 2)) for d in job.dub_ranges] == [("ml", 5.0, 10.0)]


def test_convert_with_everything_ticked_dubs_the_whole_video(client, monkeypatch, tiny_video):
    c, pr = client
    pid, _ = _ready_project(c, pr, monkeypatch, tiny_video)
    job = pr.get_job(c.post(f"/api/projects/{pid}/convert").json()["job_id"])
    assert job.dub_ranges is None  # exactly the old behaviour


def test_convert_with_nothing_ticked_is_rejected(client, monkeypatch, tiny_video):
    c, pr = client
    pid, _ = _ready_project(c, pr, monkeypatch, tiny_video)
    c.put(f"/api/projects/{pid}/analysis/ranges",
          json=[{"id": "r0", "selected": False}, {"id": "r1", "selected": False}])
    r = c.post(f"/api/projects/{pid}/convert")
    assert r.status_code == 400 and "at least one" in r.json()["error"]


def test_convert_without_a_transcript_is_unchanged(client, monkeypatch, tiny_video):
    import io
    c, pr = client
    async def fake_run(job_id): pass
    monkeypatch.setattr(pr, "run_pipeline", fake_run)
    pid = c.post("/api/projects", json={"name": "P"}).json()["id"]
    c.post(f"/api/projects/{pid}/video", files={"video": ("c.mp4", io.BytesIO(tiny_video), "video/mp4")})
    job = pr.get_job(c.post(f"/api/projects/{pid}/convert").json()["job_id"])
    assert job.dub_ranges is None


# ---- dubbing v1 (cheaper model) and the test dub -------------------------------

def test_cost_estimates_by_model():
    from server.services.pipeline import estimate_cost
    assert estimate_cost("v2", False, 60, 1) == (13500, 2.20)
    assert estimate_cost("v1", False, 60, 1) == (3000, 0.50)
    assert estimate_cost("v1", True, 60, 2) == (4000, 0.66)          # watermark: cheaper; two languages
    assert estimate_cost("v1", False, 30, 1) == (1500, 0.25)


def test_parse_srt():
    from server.services.dubbing import parse_srt
    segs = parse_srt("1\n00:00:01,500 --> 00:00:03,000\nHello there\n\n2\n00:01:00,000 --> 00:01:02,250\nSecond\nline\n")
    assert [(s.start_s, s.end_s, s.translation) for s in segs] == [(1.5, 3.0, "Hello there"), (60.0, 62.25, "Second line")]
    assert parse_srt("") == []


def test_v1_requests(tmp_path, monkeypatch):
    import httpx
    from server.services import dubbing

    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    f = tmp_path / "c.mp4"; f.write_bytes(b"x")
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.url.params.get("format_type"), request.content))
        if request.method == "POST":
            return httpx.Response(200, json={"dubbing_id": "D1", "expected_duration_sec": 9})
        if request.url.path.endswith("/D1"):
            return httpx.Response(200, json={"status": "dubbed"})
        if "/transcript/" in request.url.path:
            return httpx.Response(200, text="1\n00:00:00,000 --> 00:00:01,000\nHi\n")
        return httpx.Response(200, content=b"MP4DATA")

    real = httpx.AsyncClient
    monkeypatch.setattr(dubbing.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def go():
        did = await dubbing.v1_create(str(f), "en", "ml", watermark=True)
        st = await dubbing.v1_status(did)
        out = await dubbing.v1_download(did, "en", str(tmp_path / "o.mp4"))
        tr = await dubbing.v1_transcript(did, "en")
        return did, st, out, tr
    did, st, out, tr = asyncio.run(go())
    assert did == "D1" and st["status"] == "dubbed" and (tmp_path / "o.mp4").read_bytes() == b"MP4DATA"
    assert tr[0].translation == "Hi"
    post = seen[0]
    assert post[:2] == ("POST", "/v1/dubbing")
    for needle in (b'name="target_lang"', b"en", b'name="source_lang"', b"ml", b'name="watermark"', b"true"):
        assert needle in post[3]
    assert ("GET", "/v1/dubbing/D1/audio/en") in [(m, p) for m, p, *_ in seen]
    assert seen[-1][2] == "srt"

    # auto-detect leaves source_lang off
    seen.clear()
    asyncio.run(dubbing.v1_create(str(f), "en", "auto"))
    assert b'name="source_lang"' not in seen[0][3] and b'name="watermark"' in seen[0][3]


def test_pipeline_v1_uploads_per_language_and_places_audio(env, tmp_path, monkeypatch):
    pipeline, db = env
    src = str(tmp_path / "full.mp4")
    _video(src, 20)
    project = db.create_project("P")
    uploads = []

    async def credits(): return 100000
    async def v1_create(path, lang, source, watermark):
        uploads.append((path, lang, source, watermark, _duration(path)))
        return f"D-{lang}"
    async def wait_v1(did, estimate_s=None, on_progress=None): return {"status": "dubbed"}
    async def v1_download(did, lang, path):
        _tone(path, 1000, 8)  # dubbed clip audio; ffmpeg reads the content, not the name
        return path
    async def v1_transcript(did, lang):
        return [TranscriptSegment(id="1", start_s=0.5, end_s=2.0, translation="X")]
    async def no_v2(*a, **k): raise AssertionError("v2 project API must not be used for v1")
    for name, fn in [("_fetch_credits_remaining", credits), ("v1_create", v1_create), ("wait_for_v1", wait_v1),
                     ("v1_download", v1_download), ("v1_transcript", v1_transcript),
                     ("create_project", no_v2), ("create_language_target", no_v2)]:
        monkeypatch.setattr(pipeline, name, fn)

    job = pipeline.create_job(
        "jobv1", src, source_lang="ml", target_langs=["en", "hi"], app_project_id=project["id"],
        dub_ranges=[DubRange(start=4, end=8), DubRange(start=12, end=16)],
        dubbing_model="v1", watermark=False,
    )

    async def main():
        task = asyncio.create_task(pipeline.run_pipeline("jobv1"))
        for _ in range(400):
            await asyncio.sleep(0.05)
            if job.status == JobStatus.AWAITING_APPROVAL and "jobv1" in pipeline._approval_events:
                break
        # 8 s x 2 languages at 3,000 credits/min and $0.50/min
        assert job.estimated_credits == 800 and job.estimated_usd == pytest.approx(0.13, abs=0.01)
        pipeline.approve_job("jobv1")
        await task
    asyncio.run(main())

    assert job.status == JobStatus.COMPLETED, job.error
    assert sorted(u[1] for u in uploads) == ["en", "hi"]                       # one upload per language
    assert all(u[0].endswith("ranges_source.mp4") and u[2] == "ml" and u[3] is False for u in uploads)
    assert all(u[4] == pytest.approx(8.0, abs=0.3) for u in uploads)             # only the chosen seconds
    for out in job.outputs:
        assert _duration(out.output_path) == pytest.approx(20.0, abs=0.5)
        for t0, t1, hz in [(1, 3, 300), (5, 7, 1000), (9, 11, 300), (13, 15, 1000)]:
            assert _dominant_hz(out.output_path, t0, t1) == pytest.approx(hz, abs=30), (out.lang, t0, t1)
        assert [(round(s.start_s, 2)) for s in out.segments] == [4.5]            # subtitles back on the timeline


def test_v1_language_failure_does_not_sink_the_others(env, tmp_path, monkeypatch):
    pipeline, db = env
    src = str(tmp_path / "full.mp4"); _video(src, 10)
    project = db.create_project("P")

    async def credits(): return 1
    async def v1_create(path, lang, source, watermark):
        if lang == "hi":
            raise RuntimeError("ElevenLabs dubbing (v1) creation failed (422): language not supported")
        return "D"
    async def wait_v1(did, estimate_s=None, on_progress=None): return {"status": "dubbed"}
    async def v1_download(did, lang, path):
        _tone(path, 1000, 10); return path
    async def v1_transcript(did, lang): raise RuntimeError("nope")  # subtitles are best effort
    for name, fn in [("_fetch_credits_remaining", credits), ("v1_create", v1_create), ("wait_for_v1", wait_v1),
                     ("v1_download", v1_download), ("v1_transcript", v1_transcript)]:
        monkeypatch.setattr(pipeline, name, fn)
    job = pipeline.create_job("jobv1b", src, target_langs=["en", "hi"], app_project_id=project["id"], dubbing_model="v1")

    async def main():
        task = asyncio.create_task(pipeline.run_pipeline("jobv1b"))
        for _ in range(400):
            await asyncio.sleep(0.05)
            if job.status == JobStatus.AWAITING_APPROVAL and "jobv1b" in pipeline._approval_events:
                break
        pipeline.approve_job("jobv1b")
        await task
    asyncio.run(main())
    assert job.status == JobStatus.COMPLETED
    assert [o.lang for o in job.completed_outputs()] == ["en"]
    assert "language not supported" in job.output_for("hi").error


def test_project_model_setting_and_test_dub(client, tiny_video, monkeypatch):
    c, pr = client
    ran = []
    async def fake_run(job_id): ran.append(job_id)
    monkeypatch.setattr(pr, "run_pipeline", fake_run)
    import io
    pid = c.post("/api/projects", json={"name": "P", "target_langs": ["en", "hi"]}).json()["id"]
    assert c.get(f"/api/projects/{pid}").json()["dubbing_model"] == "v2"
    r = c.patch(f"/api/projects/{pid}", json={"dubbing_model": "v1", "v1_watermark": True})
    assert (r.json()["dubbing_model"], r.json()["v1_watermark"]) == ("v1", True)
    assert c.patch(f"/api/projects/{pid}", json={"dubbing_model": "v3"}).status_code == 400
    assert c.patch(f"/api/projects/{pid}", json={"dubbing_model": None}).status_code == 400
    assert c.post(f"/api/projects/{pid}/video", files={"video": ("a.mp4", io.BytesIO(tiny_video), "video/mp4")}).status_code == 200

    import server.services.pipeline as pl
    r = c.post(f"/api/projects/{pid}/convert", json={"sample_s": 4})
    assert r.status_code == 200 and "Test dub of 4 s into en" in r.json()["message"]
    job = pl.get_job(r.json()["job_id"])
    assert (job.dubbing_model, job.watermark, job.target_langs) == ("v1", True, ["en"])   # model carried, one language
    assert [(d.start, d.end) for d in job.dub_ranges] == [(0.0, 4.0)]
    job.status = JobStatus.COMPLETED  # the fake pipeline never ran; free the project for the next start
    assert c.post(f"/api/projects/{pid}/convert", json={"sample_s": 0}).status_code == 400
    assert c.post(f"/api/projects/{pid}/convert", json={"sample_s": 999}).status_code == 400


def test_sample_takes_the_first_seconds_across_ranges():
    from server.project_routes import _sample_ranges
    got = _sample_ranges([DubRange(start=30, end=40), DubRange(start=2, end=6, lang="ml")], 6)
    assert [(r.start, r.end) for r in got] == [(2, 6), (30, 32)]


# ---- skipping silence --------------------------------------------------------

def test_speech_parts_keep_short_pauses_and_cut_long_silence():
    from server.services.ranges import speech_parts
    spans = [(2, 5), (5.8, 9), (20, 24), (40, 41)]      # 0.8 s pause kept; 11 s and 16 s silences cut
    got = speech_parts(0, 45, spans)
    assert got == [(1.6, 9.4), (19.6, 24.4), (39.6, 41.4)]
    assert speech_parts(0, 45, []) == [(0, 45)]                       # no speech known: keep it all
    assert speech_parts(10, 30, [(20, 24), (2, 5)]) == [(19.6, 24.4)]  # only speech inside the range counts
    assert speech_parts(0, 10, [(0.1, 9.9)]) == [(0, 10)]             # padding never leaves the range


def test_plan_route_and_convert_use_the_trimmed_ranges(client, tiny_video, monkeypatch):
    c, pr = client
    import io
    import server.db as db
    ran = []
    async def fake_run(job_id): ran.append(job_id)
    monkeypatch.setattr(pr, "run_pipeline", fake_run)
    pid = c.post("/api/projects", json={"name": "P"}).json()["id"]
    assert c.get(f"/api/projects/{pid}/dub-plan").json() == {"ranges": [], "seconds": 0, "seconds_with_silence": 0}
    assert c.post(f"/api/projects/{pid}/video", files={"video": ("a.mp4", io.BytesIO(tiny_video), "video/mp4")}).status_code == 200
    segs = [{"id": f"s{i}", "start_s": a, "end_s": b, "lang": l} for i, (a, b, l) in
            enumerate([(0, 3, "ml"), (7, 8, "ml"), (9, 10, "ar")])]
    ranges = [{"id": "r0", "lang": "ml", "start": 0, "end": 8.5, "segment_ids": [], "selected": True},
              {"id": "r1", "lang": "ar", "start": 8.5, "end": 10, "segment_ids": [], "selected": False}]
    db.update_project(pid, analysis={"status": "done", "duration": 10, "segments": segs, "ranges": ranges})

    plan = c.get(f"/api/projects/{pid}/dub-plan", params={"skip_silence": "true"}).json()
    assert plan["seconds_with_silence"] == 8.5
    assert plan["ranges"][0]["parts"] == [[0.0, 3.4], [6.6, 8.4]]        # the 4 s of silence 3-7 is cut
    assert plan["seconds"] == pytest.approx(3.4 + 1.8)
    assert plan["ranges"][1]["selected"] is False

    import server.services.pipeline as pl
    r = c.post(f"/api/projects/{pid}/convert", json={"skip_silence": True})
    job = pl.get_job(r.json()["job_id"])
    assert [(d.start, d.end) for d in job.dub_ranges] == [(0.0, 3.4), (6.6, 8.4)]
    job.status = JobStatus.COMPLETED
    r = c.post(f"/api/projects/{pid}/convert")                            # default: whole range as before
    job = pl.get_job(r.json()["job_id"])
    assert [(d.start, d.end) for d in job.dub_ranges] == [(0.0, 8.5)]
    job.status = JobStatus.COMPLETED
    ranges[0]["selected"] = False
    db.update_project(pid, analysis={"status": "done", "duration": 10, "segments": segs, "ranges": ranges})
    assert c.post(f"/api/projects/{pid}/convert", json={"skip_silence": True}).status_code == 400  # nothing ticked
