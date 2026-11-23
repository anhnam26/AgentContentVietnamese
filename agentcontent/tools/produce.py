"""Production tools: narration with subtitles, and the vertical video."""

from agentcontent.harness import ToolError, ToolResult
from agentcontent.media.tts import TTSError, create_engine, srt, subtitle_cues, synthesize
from agentcontent.media.video import VideoError, find_font, load_image, render_video
from agentcontent.tools.research import source_store, web_client
from agentcontent.tools.verify import script_lines
from agentcontent.web import WebError

MAX_IMAGE_BYTES = 8_000_000


def line_visuals(ctx, lines):
    """Pick a background image and a source label for each spoken line from the sources it cites."""
    store = source_store(ctx)
    cache, images, labels = {}, {}, {}
    last_image = None
    for index, line in enumerate(lines):
        for pid in line["sources"]:
            source, _ = store.passage(pid)
            if not source:
                continue
            labels.setdefault(index, source["domain"])
            url = source.get("image")
            if url and url not in cache:
                try:
                    _, data = web_client(ctx).get(url, limit=MAX_IMAGE_BYTES)
                    cache[url] = load_image(data)
                except (WebError, ValueError):
                    cache[url] = None
            if url and cache.get(url) is not None:
                images[index] = last_image = cache[url]
                break
        if index not in images and last_image is not None:
            images[index] = last_image
    return images, labels


def produce_media(ctx, script):
    profile = ctx.profile
    workspace = ctx.workspace
    lines = script_lines(script)
    try:
        audio, timeline = synthesize(create_engine(profile.voice), [line["text"] for line in lines], workspace.dir)
    except TTSError as exc:
        raise ToolError(str(exc)) from exc
    cues = subtitle_cues(timeline)
    workspace.write_text("subs.srt", srt(cues))
    images, labels = line_visuals(ctx, lines)
    video_profile = profile.video
    try:
        video = render_video(cues, audio, workspace.path("video.mp4"), title=script["title"],
                             channel=profile.channel.name, line_images=images, line_sources=labels,
                             font_path=find_font(video_profile.font), size=(video_profile.width, video_profile.height),
                             fps=video_profile.fps, music_path=video_profile.background_music,
                             work_dir=workspace.path("frames"))
    except VideoError as exc:
        raise ToolError(str(exc)) from exc
    seconds = timeline[-1].start + timeline[-1].seconds
    return {"audio": audio.name, "subtitles": "subs.srt", "video": video.name, "seconds": round(seconds, 1),
            "cues": len(cues), "images": len({id(i) for i in images.values()})}


def text_to_speech(ctx, text):
    try:
        audio, timeline = synthesize(create_engine(ctx.profile.voice), [text], ctx.workspace.dir, "speech.mp3")
    except TTSError as exc:
        raise ToolError(str(exc)) from exc
    return ToolResult(True, f"Đã tạo {audio} ({timeline[-1].seconds:.1f}s).", artifacts=[str(audio)])


def make_video(ctx):
    data = ctx.workspace.read_json("verified.json") or {}
    script = data.get("script") or ctx.workspace.read_json("script.json")
    if not script:
        raise ToolError("Chưa có kịch bản (verified.json hoặc script.json) trong thư mục run")
    result = produce_media(ctx, script)
    return ToolResult(True, f"Đã dựng {result['video']} dài {result['seconds']}s.", data=result,
                      artifacts=[str(ctx.workspace.path(result["video"]))])


def register(registry):
    registry.tool("text_to_speech", "Chuyển một đoạn văn tiếng Việt thành giọng đọc (mp3) theo giọng trong hồ sơ.", {
        "type": "object", "required": ["text"], "properties": {
            "text": {"type": "string", "minLength": 2, "maxLength": 5000}}}, side_effect="write")(text_to_speech)
    registry.tool("make_video", "Dựng video dọc có giọng đọc và phụ đề từ kịch bản đã kiểm chứng của run.",
                  side_effect="write")(make_video)
