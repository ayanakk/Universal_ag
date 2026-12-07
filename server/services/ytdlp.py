"""Download videos from URLs using yt-dlp.

Supports YouTube, Instagram, Facebook, Twitter/X, and 1000+ other sites.
Uses the yt-dlp Python API directly (no subprocess).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

import yt_dlp


MAX_FILESIZE_MB = 500


@dataclass
class DownloadResult:
    """Metadata returned after a successful download."""

    path: str
    title: str
    duration: Optional[float]  # seconds
    platform: str


class DownloadCancelled(Exception):
    pass


@dataclass
class VideoInfo:
    title: str
    duration: Optional[float]
    platform: str
    # Available heights, best first, each with an approximate size in bytes.
    qualities: list[dict]


def _approx_size(fmt: dict) -> Optional[int]:
    return fmt.get("filesize") or fmt.get("filesize_approx")


def parse_info(info: dict) -> VideoInfo:
    """Boil yt-dlp's info dict down to what the picker needs."""
    formats = info.get("formats") or []
    best_audio = max(
        (_approx_size(f) or 0
         for f in formats
         if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")),
        default=0,
    )
    by_height: dict[int, int] = {}
    for f in formats:
        h = f.get("height")
        if not h or f.get("vcodec") in (None, "none"):
            continue
        size = _approx_size(f) or 0
        # A video-only stream needs audio added; a muxed one already has it.
        if f.get("acodec") in (None, "none"):
            size += best_audio
        by_height[h] = max(by_height.get(h, 0), size)
    qualities = [
        {"height": h, "size": by_height[h] or None} for h in sorted(by_height, reverse=True)
    ]
    return VideoInfo(
        title=info.get("title") or "video",
        duration=info.get("duration"),
        platform=info.get("extractor_key") or info.get("extractor") or "unknown",
        qualities=qualities,
    )


def get_video_info(url: str) -> VideoInfo:
    """Look a link up without downloading it."""
    if not url or not url.strip():
        raise ValueError("URL cannot be empty")
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 30}
    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as exc:
            raise RuntimeError(
                "Could not fetch video info — the URL may be invalid, private, "
                f"or from an unsupported platform. ({exc})"
            ) from exc
    if info is None:
        raise RuntimeError("yt-dlp returned no info for this URL")
    return parse_info(info)


def download_video(url: str, output_dir: str, max_height: Optional[int] = None,
                   should_stop=None) -> DownloadResult:
    """Download a video from *url* into *output_dir*.

    Returns a :class:`DownloadResult` with the local path, title, duration,
    and detected platform.

    This is a synchronous / blocking call — the pipeline runs it inside
    ``asyncio.to_thread`` so it doesn't block the event loop.
    """
    if not url or not url.strip():
        raise ValueError("URL cannot be empty")

    os.makedirs(output_dir, exist_ok=True)

    # First pass: extract info without downloading to validate the URL and
    # check the filesize.
    ydl_opts_info: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as exc:
            raise RuntimeError(
                f"Could not fetch video info — the URL may be invalid, private, "
                f"or from an unsupported platform. ({exc})"
            ) from exc

    if info is None:
        raise RuntimeError("yt-dlp returned no info for this URL")

    title: str = info.get("title", "video") or "video"
    duration: Optional[float] = info.get("duration")
    platform: str = info.get("extractor_key", info.get("extractor", "unknown")) or "unknown"

    # Second pass: download with format selection.
    output_template = os.path.join(output_dir, "url_source.%(ext)s")

    cap = max_height or 1080
    ydl_opts_download: dict = {
        "format": f"bestvideo[height<={cap}]+bestaudio/best[height<={cap}]/best",
        "merge_output_format": "mp4",
        "outtmpl": output_template,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": MAX_FILESIZE_MB * 1024 * 1024,
        # Some sites need cookies from the browser; don't attempt that
        # automatically — it can hang or fail. Let the user know instead.
        "socket_timeout": 30,
        "retries": 3,
    }
    if should_stop is not None:
        def _hook(_d):
            if should_stop():
                raise DownloadCancelled()
        ydl_opts_download["progress_hooks"] = [_hook]

    with yt_dlp.YoutubeDL(ydl_opts_download) as ydl:
        try:
            ydl.download([url])
        except DownloadCancelled:
            raise
        except yt_dlp.utils.DownloadError as exc:
            if should_stop is not None and should_stop():
                raise DownloadCancelled() from exc
            raise RuntimeError(f"Download failed: {exc}") from exc

    # yt-dlp may merge into mp4; find the actual output file.
    downloaded = os.path.join(output_dir, "url_source.mp4")
    if not os.path.isfile(downloaded):
        # Fallback: look for any file matching the template stem.
        for f in os.listdir(output_dir):
            if f.startswith("url_source"):
                downloaded = os.path.join(output_dir, f)
                break
        else:
            raise RuntimeError("yt-dlp did not produce an output file")

    return DownloadResult(
        path=downloaded,
        title=title,
        duration=duration,
        platform=platform,
    )
