# Vietnamese speech and video

`newsroom.media.render_video(script, output_dir, preview=True, progress=None)`
creates a vertical 1080×1920 H.264 MP4 with AAC speech, burned Vietnamese
captions, SRT/ASS, original editorial PNG cards, decoded WAV and a SHA-256
asset manifest. The synchronous progress callback takes `(stage, fraction)`;
call rendering in a worker thread from an async server.

Edge TTS uses the free Vietnamese HoaiMy voice. If unavailable, the renderer
looks for `ESPEAK_NG_EXE`, PATH `espeak-ng`, then `tools/**/espeak-ng.exe` and
uses its Vietnamese voice. Without working speech it raises an actionable
error; silence is never substituted. The local eSpeak voice is robotic and
requires a listening review. The optional Windows helper
`python -m newsroom.media_fallback` downloads the official upstream eSpeak NG
1.52 MSI and extracts its cabinet using Windows read APIs, without running an
installer. Its download receipt records the URL and artifact SHA-256. Use the
user-selected Microsoft Store Python 3.13 executable for all commands.
The pinned upstream artifact checksum is verified before extraction. Runtime
discovery sets `ESPEAK_DATA_PATH` for its child process, because the portable
Windows build otherwise expects installer registry entries. No registry change
is required. eSpeak NG is GPL-3.0-or-later; see upstream COPYING before
redistributing the downloaded runtime.

Audio is cached by text and voice setting; an existing checksum mismatch
stops rendering. Each synthesized segment is decoded to measure its duration
and reject silence. Caption cues span that exact duration with word-weighted
timing, rather than claiming forced word alignment. MP4 is fully decoded and
its dimensions, codec and audio duration checked before the manifest is saved.
SRT uses milliseconds; ASS uses its native centiseconds. Source footers cite
script evidence IDs; full source URLs remain in the application evidence view.

The illustrations are original editorial typography, never purported field
photographs or AI-generated images. Current free OpenRouter models provide no
eligible image output. Preview graphics are visibly marked unapproved;
rendering never grants script, source or video approval. Human source checks,
listening, caption review and visual review remain required.

Unit checks: `python -m unittest discover -s tests -p test_media.py -v`.
Actual speech/video smoke artifacts belong under `runs/media_smoke` and remain
local. There is no publishing operation.

The first-party smoke at `runs/media_smoke/render/video.mp4` rendered real
Vietnamese eSpeak audio: 12.3075 seconds of PCM speech and 12.3307 seconds after
AAC decode. Full decode, 1080×1920 H.264 dimensions, asset hashes, and a decoded
frame with Vietnamese captions were checked. Edge TTS returned HTTP 403 during
this run; the manifest records the actual local provider and robotic-voice
warning. This proves the technical media path, not human editorial approval or
natural voice quality.
