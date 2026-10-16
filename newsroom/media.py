"""Free speech and original editorial video; no publishing or approval side effects."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid
import wave
import time

import edge_tts
import imageio_ffmpeg
import httpx
from PIL import Image, ImageDraw, ImageFont

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
ROOT = Path(__file__).resolve().parents[1]
_edge_unavailable = False
CACHE_VERSION = 'vi-free-edge-google-espeak|v2|'


def speech_chunks(text, limit=180):
    """Preserve every Unicode character, splitting at whitespace boundaries."""
    chunks = []
    while len(text) > limit:
        boundary = max((i + 1 for i, char in enumerate(text[:limit]) if char.isspace()), default=0)
        if not boundary:
            raise ValueError('Speech contains a word longer than the service character limit.')
        chunks.append(text[:boundary])
        text = text[boundary:]
    if text:
        chunks.append(text)
    return chunks


def _google_speech(text, staging):
    chunks = speech_chunks(text)
    if len(chunks) > 40:
        raise ValueError('Google speech segment exceeds bounded 40-chunk limit.')
    deadline = time.monotonic() + 90
    pcm_parts = []
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=15) as client:
        for index, chunk in enumerate(chunks):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Google free speech exceeded its 90-second segment budget.')
            response = client.get('https://translate.google.com/translate_tts', params={'ie':'UTF-8', 'q':chunk, 'tl':'vi', 'client':'tw-ob'}, timeout=min(15, remaining))
            response.raise_for_status()
            if not response.headers.get('content-type', '').lower().startswith('audio/') or not response.content:
                raise ValueError('Google speech returned a non-audio response.')
            temporary = staging.with_name(staging.stem + f'.google-{index}.mp3')
            try:
                temporary.write_bytes(response.content)
                audio_duration(temporary)
                pcm_parts.append(_run([FFMPEG,'-v','error','-i',temporary,'-f','s16le','-ac','1','-ar','24000','-']).stdout)
            finally:
                temporary.unlink(missing_ok=True)
    with wave.open(str(staging), 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        for pcm in pcm_parts:
            output.writeframes(pcm)
    audio_duration(staging)


def _run(args, **kwargs):
    result = subprocess.run([str(x) for x in args], capture_output=True, timeout=600, **kwargs)
    if result.returncode:
        raise RuntimeError(f'Process exit {result.returncode}: '+result.stderr.decode('utf-8', 'replace')[-3000:])
    return result


def audio_duration(path):
    """Decode the complete stream, rejecting empty or silent speech."""
    raw = _run([FFMPEG, '-v', 'error', '-i', path, '-f', 's16le', '-ac', '1', '-ar', '16000', '-']).stdout
    import array
    samples = array.array('h', raw)
    if not samples or max(abs(s) for s in samples) < 50:
        raise ValueError('Speech asset is empty or silent; render stopped.')
    return len(samples) / 16000


def _local_executable():
    candidates = [os.environ.get('ESPEAK_NG_EXE'), shutil.which('espeak-ng')]
    candidates += [str(p) for p in (ROOT / 'tools').glob('**/espeak-ng.exe')]
    return next((p for p in candidates if p and Path(p).is_file()), None)


def _speech(text, cache):
    global _edge_unavailable
    key = hashlib.sha256((CACHE_VERSION + text).encode()).hexdigest()
    path, receipt = cache / (key + '.wav'), cache / (key + '.json')
    if path.exists() and receipt.exists():
        meta = json.loads(receipt.read_text('utf-8'))
        if meta['sha256'] != _hash(path):
            raise ValueError('Cached speech checksum mismatch: ' + str(path))
        audio_duration(path)
        return path, meta
    token = key + '.' + uuid.uuid4().hex
    temp = cache / (token + '.edge.mp3')
    staging = cache / (token + '.wav')
    try:
        if _edge_unavailable:
            raise RuntimeError('Edge TTS unavailable in this process; using local speech')
        async def synthesize():
            await asyncio.wait_for(edge_tts.Communicate(text, 'vi-VN-HoaiMyNeural').save(str(temp)), timeout=20)
        asyncio.run(synthesize())
        _run([FFMPEG, '-y', '-v', 'error', '-i', temp, '-ar', '24000', '-ac', '1', staging])
        provider, warning = 'edge_tts:vi-VN-HoaiMyNeural', None
    except Exception as exc:
        _edge_unavailable = True
        try:
            _google_speech(text, staging)
            provider, warning = 'google_translate_tts:vi', 'Unofficial free speech endpoint; availability is not guaranteed. Human listening review required.'
        except Exception as google_error:
            executable = _local_executable()
            if not executable:
                raise RuntimeError('Free Edge and Google speech unavailable. Install portable espeak-ng with Vietnamese data under tools/ or set ESPEAK_NG_EXE. No silent fallback. Cause: ' + type(google_error).__name__) from google_error
            environment = dict(os.environ)
            environment['ESPEAK_DATA_PATH'] = str(Path(executable).parent)
            _run([executable, '-v', 'vi', '-s', '155', '-w', staging, text], env=environment)
            provider, warning = 'espeak-ng:vi', 'Local synthetic voice is robotic; human listening review required.'
    finally:
        temp.unlink(missing_ok=True)
    duration = audio_duration(staging)
    meta = dict(provider=provider, warning=warning, duration_seconds=duration, sha256=_hash(staging))
    # Atomic creation prevents readers from observing incomplete audio files.
    # First completed synthesis wins; subsequent callers reuse its receipt.
    try:
        os.link(staging, path)
    except FileExistsError:
        if receipt.exists():
            staging.unlink()
            return _speech(text, cache)
        raise RuntimeError('Speech cache is incomplete; remove the orphan WAV after checking no render is active: '+str(path))
    finally:
        staging.unlink(missing_ok=True)
    receipt_temp = cache / (token + '.json')
    receipt_temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), 'utf-8')
    receipt_temp.replace(receipt)
    return path, meta


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stamp(seconds, ass=False):
    ticks = round(seconds * (100 if ass else 1000))
    base = 100 if ass else 1000
    sec, fraction = divmod(ticks, base)
    minute, sec = divmod(sec, 60)
    hour, minute = divmod(minute, 60)
    return f'{hour}:{minute:02}:{sec:02}.{fraction:02}' if ass else f'{hour:02}:{minute:02}:{sec:02},{fraction:03}'


def caption_cues(text, start, duration):
    """Allocate short readable cues by spoken word count, contiguous and bounded."""
    words = text.split()
    groups = [words[i:i+11] for i in range(0, len(words), 11)]
    cues, offset = [], 0
    for group in groups:
        end = offset + len(group)
        cues.append(dict(start=start + duration * offset / len(words), end=start + duration * end / len(words), text=' '.join(group)))
        offset = end
    return cues


def _font(size, bold=False):
    return ImageFont.truetype('C:/Windows/Fonts/arialbd.ttf' if bold else 'C:/Windows/Fonts/arial.ttf', size)


def _wrap(draw, text, font, width):
    lines, current = [], ''
    for word in text.split():
        candidate = (current + ' ' + word).strip()
        if draw.textlength(candidate, font=font) > width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    return lines + ([current] if current else [])


def _card(path, title, headline, index, evidence, preview):
    image = Image.new('RGB', (1080, 1920), '#101d32')
    draw = ImageDraw.Draw(image)
    for y in range(1920):
        draw.line((0, y, 1080, y), fill=(14 + y//170, 25 + y//140, 44 + y//100))
    draw.rectangle((76, 100, 88, 190), fill='#44e2bd')
    draw.text((115, 105), 'BẢN TIN • TIẾNG VIỆT', font=_font(35, True), fill='#44e2bd')
    draw.text((80, 235), f'{index:02d} / GÓC NHÌN HÔM NAY', font=_font(27), fill='#91a7c1')
    y = 340
    for line in _wrap(draw, headline, _font(66, True), 900)[:9]:
        draw.text((80, y), line, font=_font(66, True), fill='white')
        y += 86
    draw.rounded_rectangle((80, 1120, 1000, 1270), radius=22, fill='#203951')
    draw.text((110, 1150), 'ĐỒ HỌA BIÊN TẬP GỐC', font=_font(33, True), fill='#44e2bd')
    draw.text((110, 1200), 'Minh họa chữ • Không phải ảnh hiện trường', font=_font(27), fill='white')
    footer = 'Nguồn: ' + (', '.join(map(str, evidence)) if evidence else 'Xem hồ sơ nguồn trong ứng dụng')
    for i, line in enumerate(_wrap(draw, footer, _font(24), 900)[:2]):
        draw.text((80, 1775+i*32), line, font=_font(24), fill='#a9b9cd')
    draw.text((80, 1860), 'BẢN XEM TRƯỚC • CHƯA DUYỆT' if preview else 'CẦN KIỂM DUYỆT TRƯỚC KHI SỬ DỤNG', font=_font(25, True), fill='#ffc97a')
    image.save(path)


def render_video(script: dict, output_dir: Path, *, preview: bool = True, progress=None) -> dict:
    """Render locally; progress callback accepts (stage: str, fraction: float)."""
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    cache = output_dir.parent / '_speech_cache'
    cache.mkdir(exist_ok=True)
    sections = []
    if script.get('intro', '').strip():
        sections.append((script.get('title', 'Bản tin'), script['intro'], []))
    for item in script.get('items', []):
        if item.get('narration', '').strip():
            sections.append((item.get('headline', ''), item['narration'], item.get('evidence_ids', [])))
    if script.get('outro', '').strip():
        sections.append(('Hẹn gặp lại', script['outro'], []))
    if not sections:
        raise ValueError('Script requires nonempty Vietnamese narration.')
    cues, segments, speech_meta, elapsed = [], [], [], 0.0
    pcm_parts = []
    for index, (headline, text, evidence) in enumerate(sections, 1):
        if progress:
            progress('speech', (index-1)/len(sections)*.6)
        speech, meta = _speech(text, cache)
        local = output_dir / f'speech_{index:02}.wav'
        shutil.copyfile(speech, local)
        duration = meta['duration_seconds']
        pcm_parts.append(_run([FFMPEG, '-v', 'error', '-i', local, '-f', 's16le', '-ac', '1', '-ar', '24000', '-']).stdout)
        cues += caption_cues(text, elapsed, duration)
        card = output_dir / f'card_{index:02}.png'
        _card(card, script.get('title', ''), headline, index, evidence, preview)
        segment = output_dir / f'segment_{index:02}.mp4'
        _run([FFMPEG, '-y', '-v', 'error', '-loop', '1', '-i', card, '-t', str(duration), '-vf', 'fps=24,format=yuv420p', '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '23', '-an', segment])
        segments.append(segment)
        speech_meta.append(meta)
        elapsed += duration
    srt = output_dir / 'captions.srt'
    srt.write_text('\n\n'.join(f"{i}\n{_stamp(c['start'])} --> {_stamp(c['end'])}\n{c['text']}" for i,c in enumerate(cues,1))+'\n', 'utf-8')
    ass = output_dir / 'captions.ass'
    header = '[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,52,&H00FFFFFF,&H00FFFFFF,&H0020140A,&H8020140A,0,0,0,0,100,100,0,0,3,3,0,2,100,100,290,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    ass.write_text(header + ''.join(f"Dialogue: 0,{_stamp(c['start'],True)},{_stamp(c['end'],True)},Default,,0,0,0,,{c['text'].replace('{','').replace('}','').replace(chr(92),'')}\n" for c in cues), 'utf-8')
    concat = output_dir / 'segments.txt'
    if progress:
        progress('encoding', .65)
    concat.write_text(''.join(f"file '{p.name}'\n" for p in segments), 'utf-8')
    joined = output_dir / 'joined.mp4'
    _run([FFMPEG, '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', concat, '-c', 'copy', joined])
    video = output_dir / 'video.mp4'
    audio = output_dir / 'audio.wav'
    with wave.open(str(audio), 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        for pcm in pcm_parts:
            output.writeframes(pcm)
    # Relative ASS path avoids drive-letter escaping in FFmpeg filter syntax.
    result = subprocess.run([FFMPEG, '-y', '-v', 'error', '-i', str(joined), '-i', str(audio), '-map', '0:v:0', '-map', '1:a:0', '-t', str(elapsed), '-vf', 'ass=captions.ass', '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '23', '-c:a', 'aac', '-movflags', '+faststart', str(video)], cwd=output_dir, capture_output=True, timeout=600)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8','replace')[-3000:])
    if progress:
        progress('verify', .90)
    decoded_duration = audio_duration(audio)
    video_audio_duration = audio_duration(video)
    _run([FFMPEG, '-v', 'error', '-i', video, '-f', 'null', '-'])
    reader = imageio_ffmpeg.read_frames(str(video))
    metadata = next(reader)
    reader.close()
    if metadata['size'] != (1080,1920) or metadata['codec'] != 'h264':
        raise ValueError('Invalid video dimensions or codec')
    if abs(decoded_duration-elapsed) > max(.5, len(sections)*.1):
        raise ValueError('Audio duration drift exceeds tolerance')
    if abs(video_audio_duration-decoded_duration) > .15:
        raise ValueError('Encoded audio duration drift exceeds tolerance')
    joined.unlink()
    concat.unlink()
    for segment in segments:
        segment.unlink()
    assets = [dict(filename=p.name, bytes=p.stat().st_size, sha256=_hash(p)) for p in sorted(output_dir.iterdir()) if p.is_file() and p.name != 'manifest.json']
    manifest = dict(video='video.mp4', audio='audio.wav', subtitles=['captions.srt','captions.ass'], assets=assets, duration_seconds=decoded_duration, width=1080, height=1920, codec='h264', fps=24, preview=preview, illustration_mode='original_editorial_typography', speech=speech_meta, segments=[dict(start=c['start'],end=c['end'],text=c['text']) for c in cues], quality=dict(audio_decoded=True, video_decoded=True, human_review_required=True, approved=False, caption_timing='word-weighted within exact synthesized segment duration', ai_images_available=False))
    (output_dir/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf-8')
    if progress:
        progress('completed', 1.0)
    return manifest
