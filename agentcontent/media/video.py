"""Vertical video renderer: one PIL frame per subtitle cue, stitched by ffmpeg with the narration.

Rendering text with Pillow (instead of ffmpeg's libass) keeps Vietnamese diacritics correct on any
machine and avoids filter-path escaping problems on Windows.
"""

from io import BytesIO
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from agentcontent.media.ffmpeg import ffmpeg_exe

FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/tahomabd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
PALETTES = [((20, 30, 70), (120, 40, 120)), ((10, 60, 70), (20, 120, 90)), ((70, 20, 30), (160, 80, 30))]


class VideoError(RuntimeError):
    pass


def find_font(preferred=""):
    for candidate in [preferred, *FONT_CANDIDATES]:
        if candidate and Path(candidate).exists():
            return candidate
    raise VideoError("Không tìm thấy font có dấu tiếng Việt; đặt video.font trong profile.toml")


def gradient(size, palette):
    width, height = size
    top, bottom = palette
    base = Image.new("RGB", (1, height))
    for y in range(height):
        t = y / max(1, height - 1)
        base.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return base.resize(size)


def cover(image, size):
    """Blurred full-bleed copy behind a sharp, fitted copy: no stretched or cut-off faces."""
    image = ImageOps.exif_transpose(image).convert("RGB")
    background = ImageOps.fit(image, size).filter(ImageFilter.GaussianBlur(28))
    background = Image.blend(background, Image.new("RGB", size, (0, 0, 0)), 0.45)
    fitted = ImageOps.contain(image, (size[0], int(size[1] * 0.55)))
    background.paste(fitted, ((size[0] - fitted.width) // 2, int(size[1] * 0.18)))
    return background


def load_image(data):
    try:
        image = Image.open(BytesIO(data))
        image.load()
        if image.width < 200 or image.height < 150:
            return None
        return image
    except (OSError, Image.DecompressionBombError, ValueError):
        return None


def wrap_text(draw, text, font, width):
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_frame(background, *, title, subtitle, channel, source, font_path, size):
    frame = background.copy()
    draw = ImageDraw.Draw(frame, "RGBA")
    width, height = size
    margin = int(width * 0.07)
    title_font = ImageFont.truetype(font_path, int(width * 0.058))
    sub_font = ImageFont.truetype(font_path, int(width * 0.072))
    small = ImageFont.truetype(font_path, int(width * 0.03))

    # Channel tag and title card at the top.
    draw.text((margin, int(height * 0.045)), channel.upper(), font=small, fill=(255, 220, 90))
    title_lines = wrap_text(draw, title, title_font, width - 2 * margin - 40)[:3]
    line_height = int(title_font.size * 1.25)
    box_top = int(height * 0.075)
    box_bottom = box_top + 40 + line_height * len(title_lines)
    draw.rounded_rectangle((margin - 10, box_top, width - margin + 10, box_bottom), 28, fill=(0, 0, 0, 150))
    for i, line in enumerate(title_lines):
        draw.text((margin + 20, box_top + 20 + i * line_height), line, font=title_font, fill="white")

    # Subtitle in the lower third, white with a dark stroke for readability on any image.
    sub_lines = wrap_text(draw, subtitle, sub_font, width - 2 * margin)[:4]
    sub_height = int(sub_font.size * 1.3)
    top = int(height * 0.72) - sub_height * len(sub_lines) // 2
    for i, line in enumerate(sub_lines):
        line_width = draw.textlength(line, font=sub_font)
        draw.text(((width - line_width) / 2, top + i * sub_height), line, font=sub_font, fill="white",
                  stroke_width=6, stroke_fill="black")

    if source:
        draw.text((margin, int(height * 0.94)), f"Nguồn: {source}", font=small, fill=(230, 230, 230))
    return frame


def render_video(cues, audio_path, output_path, *, title, channel, line_images, line_sources, font_path,
                 size=(1080, 1920), fps=30, music_path="", work_dir=None):
    """cues: [{line, start, end, text}]; line_images/line_sources: per spoken line index."""
    output_path = Path(output_path)
    if music_path and not Path(music_path).is_file():
        raise VideoError(f"Không tìm thấy tệp nhạc nền: {music_path}")
    work = Path(work_dir or output_path.parent / "frames")
    work.mkdir(parents=True, exist_ok=True)
    backgrounds = {}
    listing = []
    for index, cue in enumerate(cues):
        image = line_images.get(cue["line"])
        key = id(image) if image is not None else ("gradient", cue["line"] % len(PALETTES))
        if key not in backgrounds:
            backgrounds[key] = cover(image, size) if image is not None else gradient(size, PALETTES[key[1]])
        frame = render_frame(backgrounds[key], title=title, subtitle=cue["text"], channel=channel,
                             source=line_sources.get(cue["line"], ""), font_path=font_path, size=size)
        name = f"cue_{index:03d}.png"
        frame.save(work / name)
        duration = max(0.04, cues[index + 1]["start"] - cue["start"] if index + 1 < len(cues) else cue["end"] - cue["start"])
        listing.append(f"file '{name}'\nduration {duration:.3f}\n")
    if not listing:
        raise VideoError("Không có phụ đề để dựng video")
    listing.append(f"file 'cue_{len(cues) - 1:03d}.png'\n")  # concat demuxer needs the last frame repeated
    (work / "frames.txt").write_text("".join(listing), encoding="utf-8")

    command = [ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "frames.txt",
               "-i", str(Path(audio_path).resolve())]
    if music_path:
        command += ["-stream_loop", "-1", "-i", str(Path(music_path).resolve()), "-filter_complex",
                    "[2:a]volume=0.12[m];[1:a][m]amix=inputs=2:duration=first[a]", "-map", "0:v", "-map", "[a]"]
    else:
        command += ["-map", "0:v", "-map", "1:a"]
    command += ["-vf", f"fps={fps},format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(output_path.resolve())]
    completed = subprocess.run(command, cwd=work, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=900)
    if completed.returncode != 0:
        raise VideoError(f"ffmpeg lỗi: {completed.stderr[-800:]}")
    return output_path
