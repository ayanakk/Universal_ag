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


def download_video(url: str, output_dir: str) -> DownloadResult:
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

    ydl_opts_download: dict = {
        "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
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

    with yt_dlp.YoutubeDL(ydl_opts_download) as ydl:
        try:
            ydl.download([url])
        except yt_dlp.utils.DownloadError as exc:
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
