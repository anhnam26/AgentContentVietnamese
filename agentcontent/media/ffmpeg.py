"""Locate ffmpeg (PATH first, then the binary bundled with imageio-ffmpeg) and measure media length."""

from functools import lru_cache
import re
import shutil
import subprocess


@lru_cache(maxsize=1)
def ffmpeg_exe():
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError("Không tìm thấy ffmpeg. Cài ffmpeg hoặc `pip install imageio-ffmpeg`.") from exc


def media_seconds(path, fallback=0.0):
    """Duration reported by ffmpeg's input probe (works without ffprobe)."""
    completed = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", completed.stderr)
    if not match:
        return fallback
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
