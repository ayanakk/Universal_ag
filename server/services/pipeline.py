"""Pipeline orchestrator — manages jobs and runs the dubbing workflow.

One source upload and one transcription feed any number of target languages.
The expensive, slow half of the job (translate → clone → synthesise → merge)
fans out and runs per language concurrently, and each language succeeds or
fails on its own.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from typing import Optional

from server import db, paths
from server.services import dubsteps
from server.models import (
    AUTO_DETECT,
    DubRange,
    Job,
    JobStatus,
    LanguageOutput,
    LanguageOutputStatus,
    OutputType,
    TranscriptSegment,
)
from server.services.dubbing import (
    parse_srt,
    v1_create,
    v1_download,
    v1_transcript,
    wait_for_v1,
    create_language_target,
    create_project,
    download_output,
    get_target_transcript,
    wait_for_language,
    wait_for_project,
    write_srt,
    write_vtt,
)
from server.services.arabic import keep_arabic
from server.services import ranges as rng
from server.services.ffmpeg_utils import (
    extract_audio_hq,
    compose_dub_timeline,
    cut_and_join,
    cut_audio_sample,
    audio_duration,
    fit_clip,
    convert_audio_to_mp3,
    get_video_duration,
    merge_video_with_audio,
    trim_video,
)
from server.services import tts_dub
from server.services.ytdlp import download_video

# In-memory job store
_jobs: dict[str, Job] = {}

DEFAULT_SOURCE_LANG = "ml"
DEFAULT_TARGET_LANGS = ["en"]

# Guard against N simultaneous ffmpeg encodes pinning every core when a batch
# of languages finishes dubbing at the same moment.
_MERGE_LIMIT = asyncio.Semaphore(2)

# The job's progress bar from "languages submitted" to "all done".
_FANOUT_START = 40
_FANOUT_SPAN = 57

# Credits consumed per second of video, per target language. ElevenLabs'
# pricing page lists Dubbing v2 (DUBBING_MODEL) at 13,500 credits per minute per
# language = 225/sec. One observed run used 35,279 credits for 174 s (~202/sec),
# so this slightly over-estimates, which is the safe side for a spend preview.
# The frontend uses the same figure (CREDITS_PER_MIN_PER_LANG).
_CREDITS_PER_SEC_PER_LANG = 225

# Dubbing v1, from the same pages: 2,000 credits/min with a watermark, 3,000 without.
# Through the API it is billed in dollars: $0.33/min with a watermark, $0.50 without
# (v2: $2.20/min). Keep the credit rates in step with the frontend.
_V1_CREDITS_PER_MIN = {True: 2000, False: 3000}
_USD_PER_MIN = {"v2": 2.20, "v1_watermark": 0.33, "v1": 0.50}


def estimate_cost(model: str, watermark: bool, seconds: float, languages: int) -> tuple[int, float]:
    """(credits, dollars) for dubbing ``seconds`` of video into ``languages`` languages."""
    minutes = seconds / 60 * languages
    if model == "v1":
        return int(minutes * _V1_CREDITS_PER_MIN[watermark]), round(
            minutes * _USD_PER_MIN["v1_watermark" if watermark else "v1"], 2)
    return int(seconds * languages * _CREDITS_PER_SEC_PER_LANG), round(minutes * _USD_PER_MIN["v2"], 2)

# How long (seconds) to wait for the user to approve before auto-failing.
_APPROVAL_TIMEOUT_S = 600  # 10 minutes

# Per-job approval events. Set when the user approves or cancels.
_approval_events: dict[str, asyncio.Event] = {}
_approval_decisions: dict[str, bool] = {}  # True = approved, False = cancelled


def approve_job(job_id: str) -> None:
    """Called by the approve endpoint — resumes the paused pipeline."""
    _approval_decisions[job_id] = True
    event = _approval_events.get(job_id)
    if event:
        event.set()


def cancel_job_approval(job_id: str) -> None:
    """Called by the cancel endpoint — aborts the pipeline at the approval pause."""
    _approval_decisions[job_id] = False
    event = _approval_events.get(job_id)
    if event:
        event.set()


async def _fetch_credits_remaining() -> Optional[int]:
    """Fetch the user's remaining ElevenLabs character credits."""
    import httpx as _httpx
    key = os.getenv("ELEVENLABS_API_KEY", "")
    if not key:
        return None
    try:
        async with _httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                "https://api.elevenlabs.io/v1/user/subscription",
                headers={"xi-api-key": key},
            )
            if r.status_code == 200:
                data = r.json()
                return data.get("character_limit", 0) - data.get("character_count", 0)
    except Exception:
        pass
    return None


def get_job(job_id: str) -> Optional[Job]:
    """Return the live job, falling back to the copy saved in the database."""
    job = _jobs.get(job_id)
    if job:
        return job
    raw = db.load_job_json(job_id)
    if not raw:
        return None
    job = Job.model_validate_json(raw)
    _jobs[job_id] = job
    return job


def job_work_dir(job: Job) -> str:
    """Where a job's files live: inside its project, or the legacy output dir."""
    if job.app_project_id:
        return paths.project_output_dir(job.app_project_id, job.id)
    return os.path.join(paths.OUTPUT_DIR, job.id)


def persist_job(job: Job) -> None:
    """Snapshot the job to the database. Never lets a DB error kill the pipeline."""
    try:
        db.save_job(job.id, job.app_project_id, job.status.value, job.model_dump_json())
    except Exception as exc:  # e.g. the project was deleted mid-run
        print(f"[{job.id}] Could not persist job: {exc!r}")


def create_job(
    job_id: str,
    video_path: str,
    *,
    source_lang: Optional[str] = None,
    target_langs: Optional[list[str]] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    source_url: Optional[str] = None,
    subtitles: Optional[bool] = None,
    output_type: Optional[OutputType] = None,
    app_project_id: Optional[str] = None,
    dub_ranges: Optional[list[DubRange]] = None,
    dubbing_model: str = "v2",
    watermark: bool = False,
    tts_model: str = "auto",
    step: str = "full",
    hold_export: bool = False,
    line_ids: Optional[list[str]] = None,
    auto_approve: bool = False,
) -> Job:
    # Preserve the caller's order but drop duplicates — dubbing the same
    # language twice would silently double the credit spend.
    requested = target_langs or DEFAULT_TARGET_LANGS
    langs = list(dict.fromkeys(l for l in requested if l))

    job = Job(
        id=job_id,
        video_path=video_path,
        source_lang=source_lang or DEFAULT_SOURCE_LANG,
        target_langs=langs,
        start_time=start_time,
        end_time=end_time,
        source_url=source_url,
        subtitles=True if subtitles is None else subtitles,
        output_type=output_type if output_type is not None else OutputType.VIDEO,
        outputs=[LanguageOutput(lang=l) for l in langs],
        app_project_id=app_project_id,
        dub_ranges=dub_ranges or None,
        dubbing_model=dubbing_model if dubbing_model in ("v1", "v2", "tts") else "v2",
        watermark=watermark,
        step=step,
        hold_export=hold_export,
        line_ids=line_ids,
        auto_approve=auto_approve,
        tts_model=tts_model if tts_model in ("auto", "flash", "v3") else "auto",
    )
    _jobs[job_id] = job
    persist_job(job)
    return job


def _update(job: Job, **kwargs) -> None:
    for k, v in kwargs.items():
        setattr(job, k, v)
    persist_job(job)


def _is_cancelled(job: Job) -> bool:
    return job.status == JobStatus.CANCELLED


def _sync_progress(job: Job) -> None:
    """Roll the per-language fractions up into the job's overall percentage."""
    if not job.outputs:
        return
    mean = sum(o.progress for o in job.outputs) / len(job.outputs)
    _update(job, progress=round(_FANOUT_START + _FANOUT_SPAN * mean))


def _derive_job_status(job: Job) -> JobStatus:
    """The job reflects the busiest language still working."""
    active = [
        o.status
        for o in job.outputs
        if o.status
        not in (LanguageOutputStatus.COMPLETED, LanguageOutputStatus.FAILED)
    ]
    if any(s == LanguageOutputStatus.MERGING for s in active):
        return JobStatus.MERGING
    if any(s == LanguageOutputStatus.DOWNLOADING for s in active):
        return JobStatus.DOWNLOADING
    return JobStatus.DUBBING


async def _fetch_v1(
    job: Job,
    out: LanguageOutput,
    lang_dir: str,
    upload_path: str,
    estimate_s: float,
    on_progress,
) -> tuple[str, list]:
    """Dub one language with the v1 API: upload, wait, download, take the audio.

    Returns (dubbed audio wav, subtitle segments). Subtitles are best effort: a
    failure fetching them leaves an empty list and does not fail the language.
    """
    print(f"[{job.id}] [{out.lang}] Uploading to ElevenLabs (dubbing v1)...")
    dubbing_id = await v1_create(upload_path, out.lang, job.source_lang, job.watermark)
    out.language_id = dubbing_id
    if _is_cancelled(job):
        return "", []
    await wait_for_v1(dubbing_id, estimate_s=estimate_s, on_progress=on_progress)
    if _is_cancelled(job):
        return "", []
    out.status = LanguageOutputStatus.DOWNLOADING
    out.progress = 0.75
    _sync_progress(job)
    dubbed_file = os.path.join(lang_dir, "dubbed_v1.mp4")  # a video upload comes back as MP4
    await v1_download(dubbing_id, out.lang, dubbed_file)
    audio_path = await extract_audio_hq(dubbed_file, os.path.join(lang_dir, "dubbed_audio.wav"))
    try:
        segments = await v1_transcript(dubbing_id, out.lang)
    except Exception as exc:
        print(f"[{job.id}] [{out.lang}] v1 subtitles unavailable: {exc}")
        segments = []
    return audio_path, segments


async def _wait_for_approval(job: Job) -> bool:
    """Pause until the user approves or cancels (or the wait times out)."""
    job_id = job.id
    event = asyncio.Event()
    _approval_events[job_id] = event
    try:
        approved = await asyncio.wait_for(event.wait(), timeout=_APPROVAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        approved = False
        print(f"[{job_id}] Approval timed out after {_APPROVAL_TIMEOUT_S}s")
    finally:
        _approval_events.pop(job_id, None)

    if not _approval_decisions.pop(job_id, False):
        reason = "timed out" if not approved else "cancelled by user"
        _update(job, status=JobStatus.CANCELLED, error=f"Approval {reason}")
        print(f"[{job_id}] Pipeline aborted — {reason}")
        return False
    return True


# Several text-to-speech calls at once is fine; a flood of them is not.
_TTS_LIMIT = asyncio.Semaphore(4)
_RETRY_PAUSE_S = 1.5


async def _speak_with_retry(voice_id, text, model_id, path, previous_text, next_text) -> str:
    last: Optional[Exception] = None
    for attempt in range(3):
        try:
            async with _TTS_LIMIT:
                return await tts_dub.speak(voice_id, text, model_id, path, previous_text, next_text)
        except Exception as exc:
            last = exc
            if "quota" in str(exc).lower():
                break
            await asyncio.sleep(_RETRY_PAUSE_S * (attempt + 1))
    raise RuntimeError(str(last))


def tts_estimate(model_choice: str, lines_by_lang: dict[str, list[str]]) -> tuple[int, int, float]:
    """(characters, credits, dollars) for speaking these texts, per language."""
    by_model: dict[str, int] = {}
    for lang, texts in lines_by_lang.items():
        m = tts_dub.model_for(lang, model_choice)
        by_model[m] = by_model.get(m, 0) + sum(len(t) for t in texts)
    chars = sum(by_model.values())
    credits = int(sum(n * (0.5 if m == tts_dub.FLASH else 1.0) for m, n in by_model.items()))
    return chars, credits, round(tts_dub.estimate_usd(by_model), 2)


async def _speak_lang(job: Job, out: LanguageOutput, voice_id: str, todo: list[dict],
                      all_lines: list[dict], total: float, model_choice: str) -> None:
    """Speak the given lines of one language and save each to the project. Never raises."""
    project_id = job.app_project_id
    lang_dir = dubsteps.lang_dir(project_id, out.lang)
    os.makedirs(os.path.join(lang_dir, "lines"), exist_ok=True)
    try:
        out.status = LanguageOutputStatus.DUBBING
        model_id = tts_dub.model_for(out.lang, model_choice)
        ordered = sorted(all_lines, key=lambda l: l["start"])
        ends = dict(zip([l["id"] for l in ordered], tts_dub.slot_ends([(l["start"], l["end"]) for l in ordered], total)))
        texts = {l["id"]: l["text"] for l in ordered}
        index = {l["id"]: i for i, l in enumerate(ordered)}
        done = 0
        failures: list[str] = []

        async def one(ln: dict) -> None:
            nonlocal done
            i = index[ln["id"]]
            raw = os.path.join(lang_dir, "lines", f"{ln['id']}.raw.mp3")
            prev = texts[ordered[i - 1]["id"]] if i > 0 else None
            nxt = texts[ordered[i + 1]["id"]] if i + 1 < len(ordered) else None
            try:
                await _speak_with_retry(voice_id, ln["text"], model_id, raw, prev, nxt)
                natural = await audio_duration(raw)
                tempo, status = tts_dub.fit_line(natural, ln["start"], ends[ln["id"]])
                final = os.path.join(lang_dir, "lines", f"{ln['id']}.{int(time.time() * 1000)}.wav")
                await fit_clip(raw, final, tempo, natural / tempo)
                dubsteps.set_line(project_id, out.lang, ln["id"], audio=final, audio_dur=round(natural / tempo, 2),
                                  tempo=tempo, text_at_speak=ln["text"], status=status)
            except Exception as exc:
                failures.append(str(exc))
                dubsteps.set_line(project_id, out.lang, ln["id"], status="failed")
            done += 1
            out.progress = done / max(1, len(todo))
            _sync_progress(job)

        await asyncio.gather(*(one(l) for l in todo))
        if failures and len(failures) == len(todo):
            raise RuntimeError(failures[0])
        if failures:
            out.error = f"{len(failures)} line(s) failed: {failures[0]}"

        def stage(state):
            state["langs"][out.lang]["stage"] = "dubbed"
        dubsteps.mutate(project_id, stage)
        out.status = LanguageOutputStatus.COMPLETED
        out.output_path = lang_dir  # nothing is muxed yet: the files are kept for Export
        out.progress = 1.0
        _sync_progress(job)
    except Exception as exc:
        out.status = LanguageOutputStatus.FAILED
        out.error = str(exc)
        out.progress = 1.0
        _sync_progress(job)
        print(f"[{job.id}] [{out.lang}] Failed: {exc!r}")


async def _run_speak_job(job: Job) -> None:
    """Dub step: speak the translated lines in a cloned voice, save them, mux nothing."""
    job_id = job.id
    project = db.get_project(job.app_project_id)
    state = dubsteps.get_state(job.app_project_id)
    plan: dict[str, list[dict]] = {}
    for lang in job.target_langs:
        lines = state.get("langs", {}).get(lang, {}).get("lines", [])
        if job.line_ids is not None:
            todo = [l for l in lines if l["id"] in job.line_ids and (l.get("text") or "").strip()]
        else:
            todo = [l for l in lines if (l.get("text") or "").strip() and dubsteps.line_status(l) != "ready"
                    and dubsteps.line_status(l) != "too_long"]
        if todo:
            plan[lang] = todo
    if not plan:
        raise RuntimeError("Nothing to speak: every line already has its voice")
    total = await get_video_duration(project["video_path"])

    chars, credits, usd = tts_estimate(job.tts_model, {k: [l["text"] for l in v] for k, v in plan.items()})
    remaining = await _fetch_credits_remaining()
    _update(job, characters=chars, estimated_credits=credits, estimated_usd=usd, credits_remaining=remaining)
    if not job.auto_approve:
        _update(job, status=JobStatus.AWAITING_APPROVAL, progress=8)
        print(f"[{job_id}] Awaiting approval — {chars:,} characters, about ${usd}")
        if not await _wait_for_approval(job):
            return

    voice_id = None
    try:
        _update(job, status=JobStatus.SUBMITTING, progress=12)
        segs = [TranscriptSegment(**s) for s in (project.get("analysis") or {}).get("segments", [])]
        pieces = tts_dub.pick_voice_sample(tts_dub.plan_segments(segs, None))
        work = os.path.join(dubsteps.lang_dir(job.app_project_id, "_voice"))
        sample = await cut_audio_sample(project["video_path"], pieces, os.path.join(work, "voice_sample.wav"))
        voice_id = await tts_dub.clone_voice(sample, f"dub-{job_id[:8]}")
        if _is_cancelled(job):
            return
        _update(job, status=JobStatus.DUBBING, progress=_FANOUT_START)
        all_by_lang = {l: dubsteps.get_state(job.app_project_id)["langs"][l]["lines"] for l in plan}
        await asyncio.gather(*(
            _speak_lang(job, out, voice_id, plan[out.lang], all_by_lang[out.lang], total, job.tts_model)
            for out in job.outputs if out.lang in plan
        ))
    finally:
        if voice_id:
            await tts_dub.delete_voice(voice_id)


async def _run_language(
    job: Job,
    out: LanguageOutput,
    work_dir: str,
    source_path: str,
    estimate_s: float,
    ranges: Optional[list[rng.Range]] = None,
    upload_path: Optional[str] = None,
) -> None:
    """Wait out one language target, then fetch, subtitle and mux it.

    Raises nothing — failures are recorded on *out* so sibling languages in the
    same batch still finish.

    ``source_path`` is the full video the output is built on. When ``ranges`` is
    given, only those ranges were dubbed: the dubbed track is on the joined
    clip's timeline, so it is mapped back onto the original one.

    ``upload_path`` (v1 only) is the clip to upload for this language.
    """
    job_id = job.id
    lang_dir = os.path.join(work_dir, out.lang)
    os.makedirs(lang_dir, exist_ok=True)

    try:
        out.status = LanguageOutputStatus.DUBBING

        def on_dub_progress(fraction: float) -> None:
            out.progress = fraction * 0.75
            _sync_progress(job)

        if job.dubbing_model == "v1":
            # v1: this language is its own upload. The dubbed MP4 comes back whole;
            # keep its audio and the (dubbed-language) subtitles.
            audio_path, segments = await _fetch_v1(
                job, out, lang_dir, upload_path or source_path, estimate_s, on_dub_progress)
        else:
            # Wait for translation + voice cloning + synthesis.
            dubbed = await wait_for_language(
                job.project_id,
                out.language_id,
                estimate_s=estimate_s,
                on_progress=on_dub_progress,
            )
            for w in dubbed.warnings:
                print(f"[{job_id}] [{out.lang}] Dubbing warning: {w}")

            if _is_cancelled(job):
                return

            # Download the dubbed audio track.
            out.status = LanguageOutputStatus.DOWNLOADING
            out.progress = 0.75
            _sync_progress(job)
            print(f"[{job_id}] [{out.lang}] Downloading dubbed audio...")
            audio_path = os.path.join(lang_dir, "dubbed_audio.wav")
            await download_output(dubbed.lossless_audio_url, audio_path)
            segments = None  # fetched below

        if _is_cancelled(job):
            return

        # The transcript is always fetched — it feeds the on-screen preview and
        # costs nothing extra. Subtitle files are only written when the job
        # asked for them.
        out.progress = 0.85
        _sync_progress(job)
        try:
            if segments is None:
                segments = await get_target_transcript(job.project_id, out.language_id)
            # Arabic speech stays Arabic: keep its text in subtitles and
            # restore the original audio over the dub below.
            if ranges:
                # Only the chosen ranges were dubbed; put their transcript
                # times back on the original timeline.
                segments = rng.remap_segments(segments, ranges)
                arabic_ranges = []
            else:
                arabic_ranges = keep_arabic(segments)
            if arabic_ranges:
                from server.services.ffmpeg_utils import restore_original_segments

                print(
                    f"[{job_id}] [{out.lang}] Keeping original audio for "
                    f"{len(arabic_ranges)} Arabic segment(s)"
                )
                mixed = os.path.join(lang_dir, "dubbed_audio.arabic.wav")
                async with _MERGE_LIMIT:
                    await restore_original_segments(
                        audio_path, source_path, arabic_ranges, mixed
                    )
                audio_path = mixed
            out.segments = segments
            if not job.transcript_segments:
                _update(job, transcript_segments=segments)
            with open(
                os.path.join(lang_dir, "transcript.json"), "w", encoding="utf-8"
            ) as f:
                json.dump(
                    [s.model_dump() for s in segments], f, indent=2, ensure_ascii=False
                )

            if not job.subtitles:
                print(
                    f"[{job_id}] [{out.lang}] Transcript ready "
                    f"({len(segments)} segments) — subtitles not requested"
                )
            else:
                out.srt_path = write_srt(
                    segments, os.path.join(lang_dir, f"subtitles.{out.lang}.srt")
                )
                out.vtt_path = write_vtt(
                    segments, os.path.join(lang_dir, f"subtitles.{out.lang}.vtt")
                )

                # The source-language track is identical across targets; the
                # first language to arrive writes it once for the whole job.
                if not job.source_srt_path:
                    _update(
                        job,
                        source_srt_path=write_srt(
                            segments,
                            os.path.join(
                                work_dir, f"subtitles.{job.source_label}.source.srt"
                            ),
                            track="source",
                        ),
                    )
                    write_vtt(
                        segments,
                        os.path.join(
                            work_dir, f"subtitles.{job.source_label}.source.vtt"
                        ),
                        track="source",
                    )
                print(
                    f"[{job_id}] [{out.lang}] Subtitles saved "
                    f"({len(segments)} segments)"
                )
        except Exception as exc:
            print(f"[{job_id}] [{out.lang}] Transcript unavailable: {exc}")

        if _is_cancelled(job):
            return

        if ranges:
            # Original audio everywhere except the dubbed ranges.
            print(f"[{job_id}] [{out.lang}] Placing dubbed audio back on the timeline...")
            timeline = os.path.join(lang_dir, "dubbed_audio.timeline.wav")
            async with _MERGE_LIMIT:
                await compose_dub_timeline(audio_path, source_path, ranges, timeline)
            audio_path = timeline

        if job.hold_export and job.app_project_id:
            # Keep the dubbed track and its lines on the project; Export does the mux later.
            lines = [{"id": sg.id, "start": sg.start_s + (job.start_time or 0.0),
                      "end": sg.end_s + (job.start_time or 0.0), "source_text": sg.source_text,
                      "lang": sg.lang, "text": sg.translation or "", "audio": None, "audio_dur": None,
                      "tempo": 1.0, "text_at_speak": None, "status": "ready"} for sg in (out.segments or [])]
            out.output_path = dubsteps.keep_track(
                job.app_project_id, out.lang, audio_path, lines, job.dubbing_model)
            out.status = LanguageOutputStatus.COMPLETED
            out.progress = 1.0
            _sync_progress(job)
            return

        if job.output_type == OutputType.AUDIO:
            # Audio-only mode: convert the dubbed WAV to MP3 and set it as output.
            out.status = LanguageOutputStatus.MERGING
            out.progress = 0.90
            _update(job, status=_derive_job_status(job))
            _sync_progress(job)
            print(f"[{job_id}] [{out.lang}] Converting dubbed audio to MP3 (audio-only mode)...")
            output_path = os.path.join(lang_dir, f"translated_audio.{out.lang}.mp3")
            from server.services.ffmpeg_utils import convert_audio_to_mp3
            async with _MERGE_LIMIT:
                await convert_audio_to_mp3(audio_path, output_path)
        else:
            # Default: mux the dubbed audio onto the video.
            out.status = LanguageOutputStatus.MERGING
            out.progress = 0.90
            _update(job, status=_derive_job_status(job))
            _sync_progress(job)
            print(f"[{job_id}] [{out.lang}] Merging dubbed audio with video...")
            output_path = os.path.join(lang_dir, f"translated_video.{out.lang}.mp4")
            async with _MERGE_LIMIT:
                await merge_video_with_audio(source_path, audio_path, output_path)

        out.output_path = output_path
        out.status = LanguageOutputStatus.COMPLETED
        out.progress = 1.0
        _sync_progress(job)
        print(f"[{job_id}] [{out.lang}] Done: {output_path}")

    except Exception as exc:
        import traceback
        out.status = LanguageOutputStatus.FAILED
        out.error = str(exc)
        out.progress = 1.0
        _sync_progress(job)
        print(f"[{job_id}] [{out.lang}] Failed: {exc!r}")
        traceback.print_exc()



async def _run_provider_job(job: Job, work_dir: str, base_path: str, source_path: str,
                            dub_ranges: Optional[list]) -> bool:
    """ElevenLabs Dubbing (v1 or v2). False when the job stopped early (cancelled)."""
    job_id = job.id
    # Step 1b: Pause for credit approval
    print(f"[{job_id}] Probing video duration for credit estimate...")
    try:
        duration_s = await get_video_duration(source_path)
    except Exception:
        duration_s = 60.0  # safe fallback if ffprobe fails

    num_langs = len(job.target_langs)
    estimated, estimated_usd = estimate_cost(
        job.dubbing_model, job.watermark, duration_s, num_langs)
    remaining = await _fetch_credits_remaining()

    _update(
        job,
        status=JobStatus.AWAITING_APPROVAL,
        progress=5,
        estimated_credits=estimated,
        estimated_usd=estimated_usd,
        credits_remaining=remaining,
    )
    print(
        f"[{job_id}] Awaiting approval — estimated {estimated:,} credits, "
        f"balance {f'{remaining:,}' if remaining is not None else 'unknown'} remaining"
    )

    if not await _wait_for_approval(job):
        return False

    print(f"[{job_id}] Approved — proceeding to ElevenLabs upload")

    if job.dubbing_model == "v1":
        # Dubbing v1: no shared project. Every language uploads the clip and is
        # billed on its own, so they all start here, concurrently.
        _update(job, status=JobStatus.DUBBING, progress=_FANOUT_START)
        print(f"[{job_id}] Dubbing (v1) into {', '.join(job.target_langs)}...")
        estimate_s = max(duration_s * 3, 60)
        await asyncio.gather(
            *(
                _run_language(job, out, work_dir, base_path, estimate_s, dub_ranges, source_path)
                for out in job.outputs
            )
        )
    else:
        # Step 2: Upload the source media
        _update(job, status=JobStatus.SUBMITTING, progress=8)
        print(f"[{job_id}] Uploading video to ElevenLabs...")
        created = await create_project(source_path, job.source_lang)
        _update(job, project_id=created.project_id)
        print(f"[{job_id}] Project {created.project_id} created")

        if _is_cancelled(job):
            print(f"[{job_id}] Cancelled after upload")
            return False

        # Step 3: Wait for transcription — paid for once, reused by every target
        _update(job, status=JobStatus.TRANSCRIBING, progress=10)
        print(
            f"[{job_id}] Transcribing "
            f"{'auto-detected' if job.source_lang == AUTO_DETECT else job.source_lang}"
            " audio..."
        )

        def on_transcribe_progress(fraction: float) -> None:
            _update(job, progress=round(10 + fraction * 25))

        project = await wait_for_project(
            created.project_id, on_progress=on_transcribe_progress
        )
        for w in project.warnings:
            print(f"[{job_id}] Source warning: {w}")

        if _is_cancelled(job):
            print(f"[{job_id}] Cancelled after transcription")
            return False

        # Step 4: Submit every target language — credits are spent here, once
        # per language. Submitting them all up front lets ElevenLabs work on
        # them in parallel rather than one after another.
        _update(job, status=JobStatus.DUBBING, progress=_FANOUT_START)
        print(f"[{job_id}] Dubbing into {', '.join(job.target_langs)}...")

        for out in job.outputs:
            try:
                target = await create_language_target(created.project_id, out.lang)
                out.language_id = target.language_id
                out.status = LanguageOutputStatus.DUBBING
            except Exception as exc:
                out.status = LanguageOutputStatus.FAILED
                out.error = str(exc)
                out.progress = 1.0
                print(f"[{job_id}] [{out.lang}] Could not start: {exc}")

        submitted = [o for o in job.outputs if o.language_id]
        if not submitted:
            raise RuntimeError(
                "No target language could be started: "
                + "; ".join(f"{o.lang}: {o.error}" for o in job.outputs)
            )

        if _is_cancelled(job):
            print(f"[{job_id}] Cancelled after language submission")
            return False

        # Step 5: Fan out. Each language runs its own tail concurrently.
        estimate_s = max((project.duration_sec or 60) * 3, 60)
        await asyncio.gather(
            *(
                _run_language(job, out, work_dir, base_path, estimate_s, dub_ranges)
                for out in submitted
            )
        )

    return True


async def _finish(job: Job) -> None:
    job_id = job.id
    if _is_cancelled(job):
        print(f"[{job_id}] Cancelled during dubbing")
        return False

    done = [o for o in job.outputs if o.status == LanguageOutputStatus.COMPLETED]
    failed = [o for o in job.outputs if o.status == LanguageOutputStatus.FAILED]

    if not done:
        raise RuntimeError(
            "Every target language failed: "
            + "; ".join(f"{o.lang}: {o.error}" for o in failed)
        )

    # A partial batch still ships — the failures are reported alongside.
    _update(
        job,
        status=JobStatus.COMPLETED,
        progress=100,
        output_path=done[0].output_path,
        error=(
            "; ".join(f"{o.lang}: {o.error}" for o in failed) if failed else None
        ),
    )
    print(
        f"[{job_id}] Pipeline completed! "
        f"{len(done)}/{len(job.outputs)} languages delivered"
    )



async def run_pipeline(job_id: str) -> None:
    """Run the full dubbing pipeline for *job_id*.

    Steps:
      0. (optional) Download from URL via yt-dlp
      1. (optional) Trim the video to the requested section
      2. Upload source media to ElevenLabs
      3. Wait for source transcription  — done once, shared by every language
      4. Submit every target language
      5. Per language, concurrently: dub → download → subtitle → mux
    """
    job = _jobs.get(job_id)
    if not job:
        raise RuntimeError(f"Job {job_id} not found")

    if job.step == "speak":
        try:
            await _run_speak_job(job)
            if job.status not in (JobStatus.CANCELLED,):
                await _finish(job)
        except Exception as exc:
            print(f"[{job_id}] Speak step failed: {exc!r}\n{traceback.format_exc()}")
            _update(job, status=JobStatus.FAILED, error=str(exc) or repr(exc))
        return

    work_dir = job_work_dir(job)
    os.makedirs(work_dir, exist_ok=True)

    try:
        source_path = job.video_path

        # Step 0: Download from URL if source_url is set
        if job.source_url:
            _update(job, status=JobStatus.DOWNLOADING_URL, progress=1)
            print(f"[{job_id}] Downloading video from URL: {job.source_url}")
            result = await asyncio.to_thread(download_video, job.source_url, work_dir)
            source_path = result.path
            _update(job, video_path=source_path)
            print(
                f"[{job_id}] Downloaded: {result.title} "
                f"({result.platform}, {result.duration or '?'}s)"
            )

        if _is_cancelled(job):
            print(f"[{job_id}] Cancelled after download")
            return

        # Step 1: Trim the requested section
        if job.start_time is not None or job.end_time is not None:
            _update(job, status=JobStatus.TRIMMING, progress=3)
            start = job.start_time or 0
            end_label = f"{job.end_time}s" if job.end_time is not None else "end"
            print(f"[{job_id}] Trimming to {start}s - {end_label}...")
            source_path = await trim_video(source_path, work_dir, start, job.end_time)

        # Dub only the chosen ranges: upload a short clip made of just those.
        base_path = source_path  # the full video the output is built on
        dub_ranges: Optional[list[rng.Range]] = None
        if job.dub_ranges:
            chosen = rng.clip_to_section(
                [(r.start, r.end) for r in job.dub_ranges], job.start_time, job.end_time
            )
            try:
                base_duration = await get_video_duration(base_path)
            except Exception:
                base_duration = None
            dub_ranges = rng.usable(chosen, base_duration)
            if not dub_ranges:
                raise RuntimeError("None of the selected ranges falls inside the video")
            _update(job, status=JobStatus.TRIMMING, progress=4)
            print(
                f"[{job_id}] Cutting {len(dub_ranges)} range(s), "
                f"{rng.joined_duration(dub_ranges):.1f}s of {base_duration or 0:.1f}s"
            )
            source_path = await cut_and_join(
                base_path, dub_ranges, os.path.join(work_dir, "ranges_source.mp4")
            )
            _update(
                job, dub_ranges=[DubRange(start=s, end=e) for s, e in dub_ranges]
            )

        # Save the actual source path for the merge step (survives review pause)
        _update(job, merge_source_path=base_path)

        if _is_cancelled(job):
            print(f"[{job_id}] Cancelled after trim")
            return

        if not await _run_provider_job(job, work_dir, base_path, source_path, dub_ranges):
            return
        await _finish(job)

    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[{job_id}] Pipeline failed: {exc!r}\n{tb}")
        _update(job, status=JobStatus.FAILED, error=str(exc) or repr(exc))
