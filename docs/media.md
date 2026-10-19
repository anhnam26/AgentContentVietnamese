# Vietnamese speech and video

`newsroom.media.render_video(script, output_dir, preview=True, progress=None)`
creates a vertical 1080×1920 H.264 MP4 with AAC speech, burned Vietnamese
captions, SRT/ASS, original editorial PNG cards, decoded WAV and a SHA-256
asset manifest. The synchronous progress callback takes `(stage, fraction)`;
call rendering in a worker thread from an async server.

Edge TTS uses the free Vietnamese HoaiMy voice. If unavailable, the renderer
tries the Google Translate free Vietnamese speech endpoint at its fixed host,
without environment proxies or redirects. Unicode text splits at whitespace
into at most 180 characters per request and is preserved in full. Each returned
audio chunk is decoded and checked before PCM concatenation. Requests have a
15-second timeout and a 90-second segment budget, with at most 40 chunks. This
unofficial endpoint has no availability guarantee; actual provider and warning
are recorded. Cache version v2 prevents reuse of older robotic-voice defaults.
If both remote services fail, the renderer looks for `ESPEAK_NG_EXE`, PATH
`espeak-ng`, then `tools/**/espeak-ng.exe` and
uses its Vietnamese voice. Without working speech it raises an actionable
error; silence is never substituted. The local eSpeak voice has robotic intonation.
The optional Windows helper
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
eligible image output in the catalog checked on 2026-10-20. Graphics are marked
as editorial illustrations, with no approval watermark or manual workflow step.
Automatic decode/source checks do not establish factual truth or natural voice quality.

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

The subsequent three-section Google fallback smoke is
`runs/media_smoke/google_render/video.mp4`: 10.728 seconds of speech, all three
segments recorded as `google_translate_tts:vi`. Full video/audio decode and
manifest hashes pass. The earlier eSpeak smoke remains as evidence that the
offline path also works.
