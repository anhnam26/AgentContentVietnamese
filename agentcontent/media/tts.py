"""Text-to-speech engines. EdgeTTS is the default: free Microsoft neural voices, needs Internet.

An engine turns a list of lines into one audio file plus per-line timings, so subtitles and
background images can follow the narration. Add an offline engine by implementing `synthesize_line`.
"""

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import time

from agentcontent.media.ffmpeg import ffmpeg_exe, media_seconds

EDGE_BITRATE = 48_000  # edge-tts default output: audio-24khz-48kbitrate-mono-mp3


@dataclass
class LineAudio:
    index: int
    text: str
    path: Path
    start: float = 0.0
    seconds: float = 0.0


class TTSError(RuntimeError):
    pass


def speakable(text):
    """Remove things a voice should not read: links, hashtags, emoji and markup."""
    text = re.sub(r"https?://\S+|www\.\S+", "", text)
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"[*_`~|<>\[\]{}]", "", text)
    text = "".join(ch for ch in text if ch.isprintable() and not 0x1F000 <= ord(ch) <= 0x1FAFF)
    return " ".join(text.split())


class EdgeTTS:
    name = "edge"

    def __init__(self, voice="vi-VN-HoaiMyNeural", rate="+0%"):
        self.voice = voice
        self.rate = rate

    async def _save(self, text, path, rate):
        import edge_tts
        communicate = edge_tts.Communicate(text, self.voice, rate=rate)
        with open(path, "wb") as handle:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    handle.write(chunk["data"])

    def _variants(self):
        """Yield (rate, text transform) pairs. The free service sometimes returns no audio for one
        exact (text, rate) request but works for a tiny variation, so retries perturb the request."""
        try:
            base = int(self.rate.strip().rstrip("%"))
        except ValueError:
            base = 0
        offsets = [0, 1, -1, 2, -2, 3, -3]
        transforms = [lambda t: t, lambda t: t.rstrip(".!?…") or t, lambda t: t.rstrip(".") + ","]
        for transform in transforms:
            for offset in offsets:
                yield f"{base + offset:+d}%", transform

    def synthesize_line(self, text, path, attempts=15):
        error = None
        for attempt, (rate, transform) in enumerate(self._variants()):
            if attempt >= attempts:
                break
            try:
                asyncio.run(self._save(transform(text), path, rate))
                if path.exists() and path.stat().st_size >= 1000:
                    return media_seconds(path, fallback=path.stat().st_size * 8 / EDGE_BITRATE)
                error = "không trả về âm thanh"
            except Exception as exc:  # network and service errors arrive as many different types
                error = str(exc)
            time.sleep(0.3 + 0.2 * attempt)
        raise TTSError(f"edge-tts lỗi sau {attempts} lần thử: {error}")


def create_engine(voice_profile):
    if voice_profile.engine == "edge":
        return EdgeTTS(voice_profile.voice, voice_profile.rate)
    raise TTSError(f"Engine TTS không hỗ trợ: {voice_profile.engine}")


def synthesize(engine, lines, directory, output_name="voice.mp3"):
    """Synthesize each line, then join them; returns (audio_path, [LineAudio])."""
    directory = Path(directory)
    parts_dir = directory / "voice_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    timeline, cursor = [], 0.0
    for index, raw in enumerate(lines):
        text = speakable(raw)
        if not text:
            continue
        path = parts_dir / f"line_{index:02d}.mp3"
        seconds = engine.synthesize_line(text, path)
        timeline.append(LineAudio(index, text, path, cursor, seconds))
        cursor += seconds
    if not timeline:
        raise TTSError("Không có câu nào để đọc")
    listing = parts_dir / "list.txt"
    listing.write_text("".join(f"file '{item.path.name}'\n" for item in timeline), encoding="utf-8")
    output = directory / output_name
    command = [ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listing.name,
               "-c:a", "libmp3lame", "-b:a", "128k", str(output.resolve())]
    completed = subprocess.run(command, cwd=parts_dir, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=300)
    if completed.returncode != 0:
        raise TTSError(f"Ghép âm thanh lỗi: {completed.stderr[-500:]}")
    # Re-time lines from measured part durations so drift cannot accumulate.
    total = media_seconds(output, fallback=cursor)
    scale = total / cursor if cursor else 1.0
    for item in timeline:
        item.start *= scale
        item.seconds *= scale
    return output, timeline


def _balanced_chunks(text, max_words):
    """Split at punctuation first (not inside numbers: 132,5 or 500.000), then cut each clause into even pieces."""
    import math
    chunks = []
    for clause in re.findall(r"(?:[^,.;:!?…]|(?<=\d)[,.:](?=\d))+[,.;:!?…]*", text):
        words = clause.split()
        if not words:
            continue
        if chunks and len(words) <= 2:
            chunks[-1] += " " + " ".join(words)
            continue
        pieces = math.ceil(len(words) / max_words)
        size = math.ceil(len(words) / pieces)
        chunks += [" ".join(words[i:i + size]) for i in range(0, len(words), size)]
    return chunks or [text]


def subtitle_cues(timeline, max_words=7):
    """Split each spoken line into short on-screen cues timed by character share."""
    cues = []
    for item in timeline:
        chunks = _balanced_chunks(item.text, max_words)
        total = sum(len(c) for c in chunks) or 1
        start = item.start
        for chunk in chunks:
            seconds = item.seconds * len(chunk) / total
            cues.append({"line": item.index, "start": round(start, 3), "end": round(start + seconds, 3), "text": chunk})
            start += seconds
    return cues


def srt(cues):
    def stamp(value):
        millis = int(round(value * 1000))
        hours, millis = divmod(millis, 3_600_000)
        minutes, millis = divmod(millis, 60_000)
        seconds, millis = divmod(millis, 1000)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"
    return "\n".join(f"{i}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text']}\n" for i, c in enumerate(cues, 1))
