import subprocess

import pytest


@pytest.fixture(scope="session")
def tiny_video(tmp_path_factory) -> bytes:
    """A real 10-second mp4 (uploads are checked to be readable videos)."""
    path = tmp_path_factory.mktemp("media") / "tiny.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=10",
         "-f", "lavfi", "-i", "sine=frequency=300:duration=10", "-shortest",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True,
    )
    return path.read_bytes()
