from io import BytesIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from PIL import Image

from agentcontent.config import CreatorProfile, VoiceProfile
from agentcontent.harness import ToolContext, ToolError, Workspace
from agentcontent.media import ffmpeg, tts, video
from agentcontent.media.tts import EdgeTTS, LineAudio, TTSError, create_engine, speakable, srt, subtitle_cues, synthesize
from agentcontent.media.video import VideoError, cover, find_font, gradient, load_image, render_frame, render_video
from agentcontent.sources import SourceStore
from agentcontent.tools import produce
from agentcontent.tools.publish import LocalExport, build_package
from agentcontent.web import WebError


class SubtitleTests(unittest.TestCase):
    def test_speakable_strips_links_tags_emoji(self):
        self.assertEqual(speakable("Xem ngay https://a.vn #hot 🔥 nhé"), "Xem ngay nhé")

    def test_cues_split_at_punctuation_and_cover_line(self):
        line = LineAudio(0, "Bão số 3 đổ bộ vào Quảng Ninh lúc 10h sáng nay, gió giật cấp 14.", Path("x"), 1.0, 4.0)
        cues = subtitle_cues([line], max_words=7)
        self.assertEqual([c["text"] for c in cues],
                         ["Bão số 3 đổ bộ vào", "Quảng Ninh lúc 10h sáng nay,", "gió giật cấp 14."])
        self.assertAlmostEqual(cues[0]["start"], 1.0)
        self.assertAlmostEqual(cues[-1]["end"], 5.0, places=2)

    def test_cues_keep_numbers_whole(self):
        text = "Giá vàng ở mức 132,5 triệu đồng, tăng 500.000 đồng lúc 14:30."
        shown = [cue["text"] for cue in subtitle_cues([LineAudio(0, text, Path("x"), 0.0, 6.0)], max_words=7)]
        self.assertEqual(" ".join(shown), text)
        for number in ("132,5", "500.000", "14:30."):
            self.assertTrue(any(number in cue.split() for cue in shown), (number, shown))

    def test_srt_format(self):
        text = srt([{"start": 0, "end": 1.5, "text": "Xin chào"}, {"start": 61.25, "end": 62, "text": "Hết"}])
        self.assertIn("00:00:00,000 --> 00:00:01,500", text)
        self.assertIn("00:01:01,250 --> 00:01:02,000", text)


class VideoTests(unittest.TestCase):
    def test_render_frame_with_vietnamese_text(self):
        size = (270, 480)
        frame = render_frame(gradient(size, ((0, 0, 0), (50, 50, 50))), title="Bão số 3 đổ bộ",
                             subtitle="Hơn 50.000 người được sơ tán", channel="Kênh", source="vnexpress.net",
                             font_path=find_font(), size=size)
        self.assertEqual(frame.size, size)
        self.assertIsInstance(frame, Image.Image)

    def test_load_image_and_cover(self):
        buf = BytesIO()
        Image.new("RGB", (320, 240), (40, 80, 120)).save(buf, format="PNG")
        loaded = load_image(buf.getvalue())
        self.assertIsNotNone(loaded)
        self.assertEqual(cover(loaded, (270, 480)).size, (270, 480))

        tiny = BytesIO()
        Image.new("RGB", (50, 50), (0, 0, 0)).save(tiny, format="PNG")
        self.assertIsNone(load_image(tiny.getvalue()))
        self.assertIsNone(load_image(b"not-an-image"))

    def test_render_video_validates_music_and_uses_utf8_ffmpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "voice.mp3"
            audio.write_bytes(b"mp3")
            cues = [{"line": 0, "start": 0.0, "end": 1.5, "text": "Xin chào Việt Nam"}]

            with self.assertRaisesRegex(VideoError, "nhạc nền"):
                render_video(cues, audio, root / "out.mp4", title="Tin", channel="Kênh", line_images={},
                             line_sources={}, font_path=find_font(), size=(180, 320),
                             music_path=str(root / "missing.mp3"))

            with self.assertRaisesRegex(VideoError, "Không có phụ đề"):
                render_video([], audio, root / "out.mp4", title="Tin", channel="Kênh", line_images={},
                             line_sources={}, font_path=find_font(), size=(180, 320))

            done = subprocess.CompletedProcess([], 0, "", "")
            with (
                mock.patch.object(video, "ffmpeg_exe", return_value="ffmpeg"),
                mock.patch.object(video.subprocess, "run", return_value=done) as run_mock,
            ):
                out = render_video(cues, audio, root / "out.mp4", title="Tin", channel="Kênh", line_images={},
                                   line_sources={0: "vnexpress.net"}, font_path=find_font(), size=(180, 320))
            self.assertEqual(out, root / "out.mp4")
            self.assertEqual(run_mock.call_args.kwargs["encoding"], "utf-8")
            self.assertEqual(run_mock.call_args.kwargs["errors"], "replace")


class FfmpegAndTtsTests(unittest.TestCase):
    def test_media_seconds_parses_duration_and_handles_fallback(self):
        ok = subprocess.CompletedProcess([], 1, "", "  Duration: 00:01:23.45, start: 0.000000")
        with (
            mock.patch.object(ffmpeg, "ffmpeg_exe", return_value="ffmpeg"),
            mock.patch.object(ffmpeg.subprocess, "run", return_value=ok) as run_mock,
        ):
            self.assertAlmostEqual(ffmpeg.media_seconds("a.mp3"), 83.45, places=2)
        self.assertEqual(run_mock.call_args.kwargs["encoding"], "utf-8")

        no_dur = subprocess.CompletedProcess([], 1, "", "no duration")
        with (
            mock.patch.object(ffmpeg, "ffmpeg_exe", return_value="ffmpeg"),
            mock.patch.object(ffmpeg.subprocess, "run", return_value=no_dur),
        ):
            self.assertEqual(ffmpeg.media_seconds("a.mp3", fallback=4.2), 4.2)

    def test_create_engine_variants_and_synthesize(self):
        engine = create_engine(VoiceProfile(engine="edge", voice="vi-VN-HoaiMyNeural", rate="+5%"))
        self.assertIsInstance(engine, EdgeTTS)
        variants = list(engine._variants())
        self.assertEqual(variants[0][0], "+5%")
        with self.assertRaisesRegex(TTSError, "không hỗ trợ"):
            create_engine(VoiceProfile(engine="unknown"))

        class FakeEngine:
            def synthesize_line(self, text, path):
                path.write_bytes(b"mp3")
                return 2.0

        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.CompletedProcess([], 0, "", "")
            with (
                mock.patch.object(tts, "ffmpeg_exe", return_value="ffmpeg"),
                mock.patch.object(tts.subprocess, "run", return_value=done) as run_mock,
                mock.patch.object(tts, "media_seconds", return_value=5.0),
            ):
                out, timeline = synthesize(FakeEngine(), ["Câu một.", "https://skip.only", "Câu hai."], tmp)
            self.assertEqual(out, Path(tmp) / "voice.mp3")
            self.assertEqual(len(timeline), 2)
            self.assertAlmostEqual(timeline[-1].start + timeline[-1].seconds, 5.0, places=2)
            self.assertEqual(run_mock.call_args.kwargs["encoding"], "utf-8")

            with self.assertRaisesRegex(TTSError, "Không có câu nào"):
                synthesize(FakeEngine(), ["#onlytag"], tmp)


class ProduceToolsTests(unittest.TestCase):
    def test_line_visuals_and_make_video_pipeline(self):
        img_buf = BytesIO()
        Image.new("RGB", (320, 240), (10, 20, 30)).save(img_buf, format="PNG")
        img_bytes = img_buf.getvalue()

        class FakeWeb:
            def __init__(self):
                self.calls = []

            def get(self, url, limit=0):
                self.calls.append(url)
                if "broken" in url:
                    raise WebError("HTTP 404")
                return url, img_bytes

        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, "r")
            store = SourceStore()
            store.add({"url": "https://vnexpress.net/a", "title": "A", "image": "https://vnexpress.net/a.png",
                       "paragraphs": ["Đoạn một đủ dài để tạo mã nguồn hợp lệ trong hệ thống."]})
            store.add({"url": "https://tuoitre.vn/b", "title": "B", "image": "https://tuoitre.vn/broken.png",
                       "paragraphs": ["Đoạn hai đủ dài để kiểm tra lỗi tải ảnh nền không làm dừng chạy."]})
            web = FakeWeb()
            ctx = ToolContext(workspace=ws, profile=CreatorProfile(), services={"sources": store, "web": web})

            lines = [{"text": "Câu 1", "sources": ["S1-P1"]}, {"text": "Câu 2", "sources": ["S2-P1"]}]
            images, labels = produce.line_visuals(ctx, lines)
            self.assertEqual(labels, {0: "vnexpress.net", 1: "tuoitre.vn"})
            self.assertIs(images[0], images[1])  # reuses last valid image when second image fails
            self.assertEqual(len(web.calls), 2)

            with self.assertRaisesRegex(ToolError, "Chưa có kịch bản"):
                produce.make_video(ctx)

            ws.write_json("script.json", {
                "title": "Tin nóng", "hook": {"text": "Mở đầu.", "sources": ["S1-P1"]},
                "body": [{"text": "Nội dung chính.", "sources": ["S1-P1"]}], "cta": "",
            })
            fake_timeline = [LineAudio(0, "Mở đầu.", ws.path("a.mp3"), 0.0, 2.0),
                             LineAudio(1, "Nội dung chính.", ws.path("b.mp3"), 2.0, 3.0)]
            with (
                mock.patch.object(produce, "synthesize", return_value=(ws.path("voice.mp3"), fake_timeline)),
                mock.patch.object(produce, "render_video", return_value=ws.path("video.mp4")),
            ):
                res = produce.make_video(ctx)
            self.assertTrue(res.ok)
            self.assertEqual(res.data["seconds"], 5.0)
            self.assertTrue(ws.exists("subs.srt"))

            with mock.patch.object(produce, "synthesize", return_value=(ws.path("speech.mp3"), fake_timeline[:1])):
                tts_res = produce.text_to_speech(ctx, "Xin chào")
            self.assertTrue(tts_res.ok)


class PublishTests(unittest.TestCase):
    def test_local_export_lists_only_cited_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Workspace(tmp, "r")
            workspace.path("video.mp4").write_bytes(b"fake")
            script = {"title": "T", "hook": {"text": "h", "sources": []}, "body": [{"text": "b", "sources": ["S2-P1"]}],
                      "cta": "", "caption": "Cap", "hashtags": ["tin tuc", "#tintuc", "#AI"]}
            sources = [{"id": "S1", "title": "A", "url": "https://a.vn"}, {"id": "S2", "title": "B", "url": "https://b.vn"}]
            package = build_package(workspace, script, sources)
            self.assertEqual(package["hashtags"], ["#tintuc", "#AI"])
            self.assertEqual(package["sources"], [{"title": "B", "url": "https://b.vn"}])
            result = LocalExport().publish(workspace, package)
            folder = Path(result["folder"])
            self.assertTrue((folder / "video.mp4").exists())
            self.assertIn("#tintuc #AI", (folder / "caption.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
