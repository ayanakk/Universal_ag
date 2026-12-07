"""FFmpeg helpers: trim the source and mux the dubbed audio onto the video.

Calls ffmpeg directly via asyncio subprocesses so every flag is visible and
debuggable — no wrapper library in between.
"""

from __future__ import annotations

import asyncio
import os
import subprocess


async def _run(cmd: list[str], context: str = "ffmpeg") -> str:
    """Run an ffmpeg/ffprobe command and return stdout. Raises on failure."""

    def _blocking_run() -> subprocess.CompletedProcess:
        return subprocess.run(cmd, capture_output=True)

    result = await asyncio.to_thread(_blocking_run)

    if result.returncode != 0:
        raise RuntimeError(f"{context} failed: {result.stderr.decode().strip()}")
    return result.stdout.decode().strip()


async def trim_video(
    video_path: str,
    output_dir: str,
    start_sec: float,
    end_sec: float | None = None,
) -> str:
    """Cut a section out of the video before it is sent for dubbing.

    Trimming here rather than after means only the wanted seconds are uploaded,
    transcribed and billed.  Re-encoding keeps the cut frame-accurate — stream
    copy would snap the start to the nearest keyframe and drift the dubbed
    timings.
    """
    trimmed_path = os.path.join(output_dir, "trimmed_source.mp4")
    cmd = ["ffmpeg", "-y", "-ss", str(start_sec), "-i", video_path]

    if end_sec is not None:
        cmd += ["-t", str(end_sec - start_sec)]

    cmd += [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        trimmed_path,
    ]

    await _run(cmd, context="Trim")
    return trimmed_path


async def merge_video_with_audio(
    video_path: str,
    audio_path: str,
    output_path: str,
) -> str:
    """Mux the dubbed audio track onto the original video.

    The dubbed audio from ElevenLabs is often slightly shorter than the source
    video (speech compression, trailing silence trimmed, etc.).  Using
    ``-shortest`` would cut the video at the audio's end, producing a visually
    truncated output.  Instead we pad the audio with silence up to the video
    duration via the ``apad`` filter so the full video always plays through.
    """
    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-i", audio_path,
        "-c:v", "copy",
        # Pad the dubbed track with silence to match the video length, then
        # encode as AAC so it is carried inside MP4.
        "-filter_complex", "[1:a]apad[a]",
        "-map", "0:v:0",
        "-map", "[a]",
        "-c:a", "aac",
        "-b:a", "192k",
        # apad produces infinite audio, so -shortest is REQUIRED: the padded
        # audio never ends first, so this stops exactly at the video's end.
        # Without it ffmpeg never finishes and the output is empty/corrupt.
        "-shortest",
        "-map_metadata", "0",
        # Move the moov atom to the front of the file so browsers and media
        # players can start streaming / playing before the full download
        # completes.  Without this, a 400 MB file must be fully received
        # before a single frame renders.
        "-movflags", "+faststart",
        output_path,
    ]
    await _run(cmd, context="Merge")
    return output_path


async def restore_original_segments(
    dubbed_audio: str,
    original_media: str,
    ranges: list[tuple[float, float]],
    output_path: str,
) -> str:
    """Silence the dubbed track in each range and play the original audio
    there instead (used to keep Arabic speech in the speaker's own voice)."""
    mute = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in ranges)
    parts = [f"[0:a]aresample=44100,aformat=channel_layouts=stereo,"
             f"volume=0:enable='{mute}'[d]"]
    labels = ["[d]"]
    for i, (s, e) in enumerate(ranges):
        ms = int(s * 1000)
        parts.append(
            f"[1:a]atrim={s:.3f}:{e:.3f},asetpts=PTS-STARTPTS,"
            f"aresample=44100,aformat=channel_layouts=stereo,"
            f"adelay={ms}|{ms}[o{i}]"
        )
        labels.append(f"[o{i}]")
    parts.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:normalize=0:duration=first[a]"
    )
    cmd = [
        "ffmpeg", "-y",
        "-i", dubbed_audio,
        "-i", original_media,
        "-filter_complex", ";".join(parts),
        "-map", "[a]",
        output_path,
    ]
    await _run(cmd, context="RestoreArabic")
    return output_path


async def get_video_duration(video_path: str) -> float:
    """Return the duration of a video file in seconds using ffprobe."""
    import json as _json

    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        video_path,
    ]
    output = await _run(cmd, context="ffprobe")
    data = _json.loads(output)
    return float(data["format"]["duration"])


async def convert_audio_to_mp3(
    audio_path: str,
    output_path: str,
    bitrate: str = "192k",
) -> str:
    """Convert a WAV audio file to MP3 for audio-only output mode."""
    cmd = [
        "ffmpeg", "-y",
        "-i", audio_path,
        "-c:a", "libmp3lame",
        "-b:a", bitrate,
        output_path,
    ]
    await _run(cmd, context="ConvertAudio")
    return output_path



async def extract_audio_wav(video_path: str, output_path: str) -> str:
    """Decode a video's audio to mono 16 kHz WAV, the input speech models expect."""
    await _run(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            output_path,
        ],
        context="Extract audio",
    )
    return output_path


async def extract_audio_hq(video_path: str, output_path: str) -> str:
    """The audio of a (dubbed) video as 44.1 kHz stereo WAV, for placing back on a timeline."""
    await _run(
        ["ffmpeg", "-y", "-i", video_path, "-vn", "-ac", "2", "-ar", "44100",
         "-c:a", "pcm_s16le", output_path],
        context="Extract dubbed audio",
    )
    return output_path


async def cut_and_join(
    video_path: str,
    ranges: list[tuple[float, float]],
    output_path: str,
) -> str:
    """Cut each (start, end) range out of the video and join them end to end.

    This short clip is what gets uploaded for dubbing, so only the chosen
    seconds are transcribed and billed. Re-encoded for frame-accurate cuts.
    """
    parts, labels = [], []
    for i, (s, e) in enumerate(ranges):
        parts.append(f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    parts.append("".join(labels) + f"concat=n={len(ranges)}:v=1:a=1[v][a]")
    await _run(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-filter_complex", ";".join(parts),
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            output_path,
        ],
        context="CutRanges",
    )
    return output_path


async def compose_dub_timeline(
    dubbed_audio: str,
    original_media: str,
    ranges: list[tuple[float, float]],
    output_path: str,
    fade: float = 0.08,
) -> str:
    """Rebuild a full-length audio track: original sound everywhere, except in
    each range, where the matching piece of the dubbed track plays instead.

    ``dubbed_audio`` is on the joined clip's timeline (ranges back to back);
    each piece is cut from there and placed at its original timestamp. Pieces
    get a short fade in and out so a join never clicks. The output is as long
    as the original media's audio.
    """
    mute = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in ranges)
    parts = [
        "[0:a]aresample=44100,aformat=channel_layouts=stereo,"
        f"volume=0:enable='{mute}'[o]"
    ]
    labels = ["[o]"]
    pos = 0.0
    for i, (s, e) in enumerate(ranges):
        length = e - s
        f = min(fade, length / 4)
        ms = int(s * 1000)
        parts.append(
            f"[1:a]atrim={pos:.3f}:{pos + length:.3f},asetpts=PTS-STARTPTS,"
            "aresample=44100,aformat=channel_layouts=stereo,"
            f"afade=t=in:d={f:.3f},afade=t=out:st={length - f:.3f}:d={f:.3f},"
            f"adelay={ms}|{ms}[d{i}]"
        )
        labels.append(f"[d{i}]")
        pos += length
    parts.append(
        "".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=first[a]"
    )
    await _run(
        [
            "ffmpeg", "-y",
            "-i", original_media,
            "-i", dubbed_audio,
            "-filter_complex", ";".join(parts),
            "-map", "[a]",
            output_path,
        ],
        context="ComposeTimeline",
    )
    return output_path
