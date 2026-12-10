from pathlib import Path
import tempfile
import unittest

from PIL import Image

from agentcontent.media.tts import LineAudio, speakable, srt, subtitle_cues
from agentcontent.media.video import find_font, gradient, render_frame
from agentcontent.tools.publish import LocalExport, build_package
from agentcontent.harness import Workspace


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
