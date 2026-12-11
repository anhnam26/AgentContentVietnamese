import tempfile
import unittest

import httpx

from agentcontent.harness import ToolContext, ToolError, Workspace
from agentcontent.tools.publish import MB, TikTokPublisher, publish_package, upload_plan
from agentcontent.tools.research import fetch_url

PACKAGE = {"title": "Tin", "caption": "Bão số 3 đổ bộ.", "hashtags": ["#tintuc"], "video": "video.mp4",
           "sources": [], "seconds": 40}


class Response:
    def __init__(self, status, payload=None):
        self.status_code = status
        self.payload = payload

    def json(self):
        if self.payload is None:
            raise ValueError
        return self.payload


class FakeTikTok:
    def __init__(self, statuses=("PROCESSING_UPLOAD", "SEND_TO_USER_INBOX"), options=("SELF_ONLY",)):
        self.calls = []
        self.statuses = list(statuses)
        self.options = list(options)

    def post(self, url, json=None, headers=None):
        path = url.split("open.tiktokapis.com", 1)[1]
        self.calls.append(("POST", path, json, headers))
        ok = {"code": "ok", "message": "", "log_id": "x"}
        if path.endswith("creator_info/query/"):
            return Response(200, {"data": {"privacy_level_options": self.options,
                                           "max_video_post_duration_sec": 600}, "error": ok})
        if path.endswith("/init/"):
            return Response(200, {"data": {"publish_id": "p1", "upload_url": "https://upload.example/u?x=1"},
                                  "error": ok})
        if path.endswith("status/fetch/"):
            return Response(200, {"data": {"status": self.statuses.pop(0)}, "error": ok})
        return Response(404, {})

    def put(self, url, content=None, headers=None):
        self.calls.append(("PUT", url, len(content), headers))
        return Response(201)


class TikTokTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Workspace(self.tmp.name, "r")
        self.workspace.path("video.mp4").write_bytes(b"0" * 1234)

    def test_upload_plan_follows_media_transfer_rules(self):
        self.assertEqual(upload_plan(1234), (1234, [(0, 1233)]))
        size = 150 * MB + 123
        chunk, ranges = upload_plan(size)
        self.assertEqual((chunk, len(ranges)), (10 * MB, 15))
        self.assertEqual(ranges[-1], (140 * MB, size - 1))  # trailing bytes merged into the last chunk

    def test_draft_uploads_to_inbox(self):
        client = FakeTikTok()
        result = TikTokPublisher("tok", "draft", client=client, poll_seconds=0).publish(self.workspace, PACKAGE)
        self.assertEqual(result["status"], "SEND_TO_USER_INBOX")
        method, path, body, headers = client.calls[0]
        self.assertEqual(path, "/v2/post/publish/inbox/video/init/")
        self.assertEqual(body, {"source_info": {"source": "FILE_UPLOAD", "video_size": 1234, "chunk_size": 1234,
                                                "total_chunk_count": 1}})
        self.assertEqual(headers["Authorization"], "Bearer tok")
        put = client.calls[1]
        self.assertEqual(put[3]["Content-Range"], "bytes 0-1233/1234")

    def test_auto_posts_privately_with_ai_label(self):
        client = FakeTikTok(statuses=["PUBLISH_COMPLETE"])
        publisher = TikTokPublisher("tok", "auto", {"privacy_level": "SELF_ONLY"}, client, poll_seconds=0)
        self.assertEqual(publisher.publish(self.workspace, PACKAGE)["status"], "PUBLISH_COMPLETE")
        init = client.calls[1]
        self.assertEqual(init[1], "/v2/post/publish/video/init/")
        self.assertEqual(init[2]["post_info"]["privacy_level"], "SELF_ONLY")
        self.assertTrue(init[2]["post_info"]["is_aigc"])
        self.assertIn("#tintuc", init[2]["post_info"]["title"])

    def test_rejects_privacy_not_offered_and_failed_status(self):
        publisher = TikTokPublisher("tok", "auto", {"privacy_level": "PUBLIC_TO_EVERYONE"}, FakeTikTok(),
                                    poll_seconds=0)
        with self.assertRaisesRegex(ToolError, "quyền riêng tư"):
            publisher.publish(self.workspace, PACKAGE)
        client = FakeTikTok(statuses=["FAILED"])
        with self.assertRaisesRegex(ToolError, "từ chối"):
            TikTokPublisher("tok", "draft", client=client, poll_seconds=0).publish(self.workspace, PACKAGE)

    def test_missing_token_falls_back_to_export(self):
        result = publish_package(self.workspace, dict(PACKAGE), "draft", token=None)
        self.assertEqual(result["export"]["status"], "exported")
        self.assertEqual(result["tiktok"]["status"], "skipped")

    def test_empty_video_and_network_errors_fall_back_to_export(self):
        with self.assertRaisesRegex(ToolError, "0 byte"):
            upload_plan(0)
        with self.assertRaisesRegex(ToolError, "0 byte"):
            upload_plan(-5)

        class OfflineClient:
            def post(self, *args, **kwargs):
                raise httpx.ConnectError("mất mạng")

        result = publish_package(self.workspace, dict(PACKAGE), "draft", token="tok", client=OfflineClient())
        self.assertEqual(result["export"]["status"], "exported")
        self.assertEqual(result["tiktok"]["status"], "skipped")
        self.assertIn("lỗi kết nối", result["tiktok"]["reason"])

        class DropOnUpload(FakeTikTok):
            def put(self, *args, **kwargs):
                raise httpx.ReadTimeout("timeout upload")

        result = publish_package(self.workspace, dict(PACKAGE), "draft", token="tok", client=DropOnUpload())
        self.assertEqual(result["export"]["status"], "exported")
        self.assertEqual(result["tiktok"]["status"], "skipped")
        self.assertIn("lỗi kết nối", result["tiktok"]["reason"])


class HomepageTests(unittest.TestCase):
    def test_homepage_is_not_an_article(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ToolError, "trang chủ"):
                fetch_url(ToolContext(workspace=Workspace(tmp, "r")), "https://baomoi.com/")


if __name__ == "__main__":
    unittest.main()
