import contextlib
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from agentcontent.config import AgentConfig, CreatorProfile, PathConfig
from agentcontent.ui import data
from agentcontent.ui.jobs import Approvals, Busy, Jobs
from agentcontent.ui.server import App, is_running, make_server, stop

VALID_PROFILE = '[channel]\nname = "Kênh thử"\n[publish]\nmode = "export"\n'


def make_run(root, run_id="20261208-100000-abcdef"):
    run = Path(root) / run_id
    topic = run / "topic-1"
    topic.mkdir(parents=True)
    (run / "topics.json").write_text(json.dumps({"topics": [{"query": "giá vàng", "angle": "giá tăng"}]}), "utf-8")
    (run / "summary.json").write_text(json.dumps([{"topic": "giá vàng", "status": "ok"}]), "utf-8")
    (topic / "topic.json").write_text(json.dumps({"query": "giá vàng", "angle": "giá tăng"}), "utf-8")
    (topic / "research.json").write_text(json.dumps({"summary": "Giá vàng tăng", "key_points": []}), "utf-8")
    script = {"title": "Vàng", "hook": {"text": "Giá vàng tăng.", "sources": ["S1-P1"]},
              "body": [{"text": "Vàng lên 90 triệu.", "sources": ["S1-P2"]}], "caption": "c", "hashtags": ["#vang"]}
    (topic / "script.json").write_text(json.dumps(script), "utf-8")
    (topic / "verified.json").write_text(json.dumps({
        "script": script, "estimated_seconds": 50,
        "checks": [{"attempt": 1, "problems": [{"part": "body[0]", "reason": "thiếu số"}]}]}), "utf-8")
    (topic / "sources.json").write_text(json.dumps([
        {"id": "S1", "url": "https://a.vn/x", "title": "Bài A", "domain": "a.vn",
         "passages": [{"id": "S1-P1", "text": "Giá vàng tăng"}, {"id": "S1-P2", "text": "90 triệu"}]},
        {"id": "S2", "url": "https://b.vn/y", "title": "Bài B", "domain": "b.vn", "passages": []}]), "utf-8")
    (topic / "video.mp4").write_bytes(bytes(range(256)) * 4)
    (run / "transcript.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in [
        {"ts": "2026-12-08T10:00:00.000", "event": "phase_start", "phase": "discover", "workspace": str(run)},
        {"ts": "2026-12-08T10:00:01.000", "event": "model_turn", "content": "", "prompt_tokens": 10,
         "completion_tokens": 5, "latency": 1.0, "tool_calls": [{"name": "google_trends", "arguments": {}}]},
        {"ts": "2026-12-08T10:00:02.000", "event": "phase_end", "phase": "discover", "status": "ok", "seconds": 2},
    ]) + "\n", "utf-8")
    return run


class DataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.run = make_run(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_runs_reports_status_topics_and_progress(self):
        (self.root / "chat-20261208-1").mkdir()
        runs = data.list_runs(self.root)
        self.assertEqual([r["id"] for r in runs], [self.run.name])  # chat sessions are not pipeline runs
        self.assertEqual(runs[0]["status"], "ok")
        self.assertEqual(runs[0]["topics"][0]["phases"], ["research", "write", "verify"])
        self.assertTrue(runs[0]["topics"][0]["video"])

    def test_topic_detail_marks_cited_sources_and_flattens_problems(self):
        detail = data.topic_detail(self.run, 1)
        self.assertEqual([line["part"] for line in detail["lines"]], ["hook", "body[0]"])
        self.assertEqual(detail["problems"], [{"part": "body[0]", "reason": "thiếu số", "attempt": 1}])
        self.assertEqual({s["id"]: s["cited"] for s in detail["sources"]}, {"S1": True, "S2": False})
        self.assertEqual(detail["files"]["video.mp4"], f"/files/{self.run.name}/topic-1/video.mp4")

    def test_checked_draft_and_legacy_script_are_not_confused(self):
        topic = self.run / "topic-1"
        detail = data.topic_detail(self.run, 1)
        self.assertIsNone(detail["unchecked_sourced_lines"])
        self.assertEqual(detail["draft_lines"], [])
        old = json.loads((topic/"script.json").read_text("utf-8"))
        old["hook"]["text"] = "Bản nháp ban đầu."
        (topic/"draft.json").write_text(json.dumps(old),encoding="utf-8")
        info = json.loads((topic/"verified.json").read_text("utf-8"))
        info.update(selected_round=2,judge_incomplete=True,unchecked_sourced_lines=["hook"])
        (topic/"verified.json").write_text(json.dumps(info),encoding="utf-8")
        result = data.topic_detail(self.run,1)
        self.assertEqual(result["draft_lines"][0]["text"],"Bản nháp ban đầu.")
        self.assertEqual(result["lines"][0]["text"],"Giá vàng tăng.")
        self.assertEqual(result["unchecked_sourced_lines"],["hook"])
        self.assertTrue(result["judge_incomplete"])
        self.assertEqual(result["selected_round"],2)

    def test_run_events_pages_by_line(self):
        first = data.run_events(self.root, self.run.name, after=0, limit=2)
        self.assertEqual(first["next"], 2)
        self.assertEqual(first["events"][1]["tool_calls"][0]["name"], "google_trends")
        self.assertEqual(first["events"][1]["tokens"], 15)
        rest = data.run_events(self.root, self.run.name, after=first["next"])
        self.assertEqual([e["event"] for e in rest["events"]], ["phase_end"])

    def test_resolve_file_rejects_escapes_and_unknown_types(self):
        self.assertIsNotNone(data.resolve_file(self.root, f"{self.run.name}/topic-1/video.mp4"))
        self.assertIsNone(data.resolve_file(self.root, "../outside.mp4"))
        self.assertIsNone(data.resolve_file(self.root, f"{self.run.name}/topic-1/topic.json"))

    def test_eval_reports_reads_summary_and_judge(self):
        report = self.root / "eval" / "20261208-1"
        report.mkdir(parents=True)
        (report / "report.json").write_text(json.dumps({"summary": [{"model": "m"}], "rows": [{"task": "t1"}]}),
                                            "utf-8")
        (report / "report.md").write_text("Giám khảo: qwen\n", "utf-8")
        self.assertEqual(data.eval_reports(self.root / "eval"),
                         [{"id": "20261208-1", "judge": "qwen", "summary": [{"model": "m"}], "tasks": ["t1"]}])

    def test_model_status_never_raises(self):
        class Broken:
            def get(self, *args, **kwargs):
                raise OSError("down")
        status = data.model_status(AgentConfig(), client=Broken())
        self.assertFalse(status["reachable"])

    def test_model_status_closes_default_httpx_client(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.get.return_value.json.return_value = {"models": [{"name": "qwen3:4b-instruct"}]}
        with mock.patch("httpx.Client", return_value=fake):
            status = data.model_status(AgentConfig())
        self.assertTrue(status["reachable"])
        self.assertTrue(status["installed"])
        fake.__exit__.assert_called_once()


class ApprovalsTest(unittest.TestCase):
    def test_answer_unblocks_the_waiting_tool(self):
        approvals = Approvals(timeout=5)
        tool = SimpleNamespace(name="publish_tiktok", description="Đăng video")
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(approvals.ask(tool, {"mode": "draft"})))
        worker.start()
        for _ in range(100):
            if approvals.pending():
                break
            time.sleep(0.01)
        pending = approvals.pending()
        self.assertEqual(pending[0]["arguments"], {"mode": "draft"})
        self.assertTrue(approvals.answer(pending[0]["id"], True))
        worker.join(2)
        self.assertEqual(outcome, [True])
        self.assertEqual(approvals.pending(), [])

    def test_unanswered_request_is_denied_after_timeout(self):
        approvals = Approvals(timeout=0.05)
        self.assertFalse(approvals.ask(SimpleNamespace(name="t", description=""), {}))
        self.assertFalse(approvals.answer("99", True))


class FakeWorkflow:
    calls = []
    gate = None

    def __init__(self, session, topic=None):
        self.session, self.topic = session, topic

    def run(self, start=None, until=None):
        if FakeWorkflow.gate:
            FakeWorkflow.gate.wait(2)
        FakeWorkflow.calls.append(("run", self.topic, self.session.profile.content.topics_per_run, start, until))
        return [{"topic": "x", "status": "ok"}]

    def run_topic_phase(self, index, name):
        FakeWorkflow.calls.append(("phase", index, name))
        return {"mode": "export"}


def fake_session_factory(seen):
    def open_session(run_id=None, **kwargs):
        seen.append((run_id, kwargs))
        return SimpleNamespace(workspace=SimpleNamespace(run_id=run_id or "new-run"), profile=CreatorProfile())
    return open_session


def wait_done(jobs):
    for _ in range(300):
        if not jobs.busy():
            return jobs.current()
        time.sleep(0.01)
    raise AssertionError("job did not finish")


class JobsTest(unittest.TestCase):
    def setUp(self):
        FakeWorkflow.calls, FakeWorkflow.gate = [], None
        self.seen = []
        self.jobs = Jobs(open_session=fake_session_factory(self.seen), workflow=FakeWorkflow)

    def test_run_passes_topic_count_and_ui_approver(self):
        self.jobs.start_run(count=9, until="verify")
        job = wait_done(self.jobs)
        self.assertEqual(job["status"], "done")
        self.assertEqual(FakeWorkflow.calls, [("run", None, 3, None, "verify")])  # count is capped at 3
        self.assertEqual(self.seen[0][1]["approver"], self.jobs.approvals.ask)
        self.assertEqual(job["run_id"], "new-run")

    def test_publish_reruns_only_that_topic_without_loading_the_model(self):
        self.jobs.start_publish("r1", 2)
        self.assertEqual(wait_done(self.jobs)["result"], {"mode": "export"})
        self.assertEqual(FakeWorkflow.calls, [("phase", 2, "publish")])
        self.assertEqual(self.seen[0][0], "r1")
        self.assertFalse(self.seen[0][1]["ensure_model"])

    def test_second_job_is_refused_while_one_runs(self):
        FakeWorkflow.gate = threading.Event()
        self.jobs.start_run(topic="giá vàng")
        with self.assertRaises(Busy):
            self.jobs.start_publish("r1", 1)
        FakeWorkflow.gate.set()
        wait_done(self.jobs)

    def test_failure_is_reported_on_the_job(self):
        def broken(*args, **kwargs):
            raise RuntimeError("Ollama tắt")
        jobs = Jobs(open_session=broken, workflow=FakeWorkflow)
        jobs.start_run()
        job = wait_done(jobs)
        self.assertEqual(job["status"], "failed")
        self.assertIn("Ollama tắt", job["error"])


class ServerTest(unittest.TestCase):
    def setUp(self):
        FakeWorkflow.calls, FakeWorkflow.gate = [], None
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.run = make_run(root / "runs")
        self.profile = root / "profile.toml"
        self.profile.write_text(VALID_PROFILE, encoding="utf-8")
        (root / "agent.toml").write_text("[model]\n", encoding="utf-8")
        config = AgentConfig(paths=PathConfig(runs=str(root / "runs"), eval_runs=str(root / "eval"),
                                              archive_db=str(root / "none.sqlite")))
        self.jobs = Jobs(open_session=fake_session_factory([]), workflow=FakeWorkflow)
        app = App(config=config, jobs=self.jobs, profile_path=self.profile, agent_path=root / "agent.toml")
        self.server = make_server(app, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = json.dumps(body).encode() if body is not None else None
        sent = {"Content-Type": "application/json", "X-Requested-With": "agentcontent"} if body is not None else {}
        sent.update(headers or {})
        conn.request(method, path, payload, sent)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response, raw

    def test_index_and_runs_api(self):
        response, raw = self.request("GET", "/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"AgentContent", raw)
        csp = response.getheader("Content-Security-Policy")
        self.assertIn("default-src 'self'", csp)  # no inline or third-party script can run in the page
        self.assertIn("frame-ancestors 'none'", csp)
        response, raw = self.request("GET", "/api/runs")
        self.assertEqual(json.loads(raw)[0]["id"], self.run.name)
        response, raw = self.request("GET", f"/api/runs/{self.run.name}")
        self.assertEqual(json.loads(raw)["details"][0]["topic"]["query"], "giá vàng")

    def test_foreign_host_header_is_refused(self):  # DNS rebinding: a remote page resolving to 127.0.0.1
        response, _ = self.request("GET", "/api/runs", headers={"Host": "evil.example:8765"})
        self.assertEqual(response.status, 403)

    def test_post_without_csrf_header_is_refused(self):
        response, _ = self.request("POST", "/api/run", {"topic": "x"}, headers={"X-Requested-With": ""})
        self.assertEqual(response.status, 403)
        response, _ = self.request("POST", "/api/run", {"topic": "x"}, headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status, 403)
        self.assertEqual(FakeWorkflow.calls, [])

    def test_start_run_and_reject_bad_run_id(self):
        response, raw = self.request("POST", "/api/run", {"topic": "giá vàng", "count": 1})
        self.assertEqual(response.status, 202)
        self.assertEqual(json.loads(raw)["kind"], "run")
        wait_done(self.jobs)
        for bad_id in ("../x", "..", "."):
            response, _ = self.request("POST", "/api/publish", {"run_id": bad_id, "topic": 1})
            self.assertEqual(response.status, 400, bad_id)
            response, _ = self.request("POST", "/api/run", {"run_id": bad_id})
            self.assertEqual(response.status, 400, bad_id)
        response, _ = self.request("GET", "/api/runs/..")
        self.assertEqual(response.status, 400)
        response, _ = self.request("POST", "/api/publish", {"run_id": self.run.name, "topic": 0})
        self.assertEqual(response.status, 400)

    def test_rejects_invalid_after_query_and_negative_content_length(self):
        response, _ = self.request("GET", f"/api/runs/{self.run.name}/events?after=abc")
        self.assertEqual(response.status, 400)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/api/run")
        conn.putheader("Host", f"127.0.0.1:{self.port}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Requested-With", "agentcontent")
        conn.putheader("Content-Length", "-1")
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 400)

    def test_video_supports_range_requests_and_blocks_traversal(self):
        path = f"/files/{self.run.name}/topic-1/video.mp4"
        response, raw = self.request("GET", path, headers={"Range": "bytes=10-19"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), "bytes 10-19/1024")
        self.assertEqual(raw, bytes(range(10, 20)))
        response, _ = self.request("GET", "/files/..%2F..%2Fprofile.toml")
        self.assertEqual(response.status, 404)

    def test_profile_is_validated_before_saving(self):
        response, raw = self.request("POST", "/api/config/profile", {"text": '[publish]\nmode = "sai"\n'})
        self.assertEqual(response.status, 400)
        self.assertIn("publish.mode", json.loads(raw)["error"])
        self.assertEqual(self.profile.read_text(encoding="utf-8"), VALID_PROFILE)
        new_text = VALID_PROFILE.replace("Kênh thử", "Kênh mới")
        response, _ = self.request("POST", "/api/config/profile", {"text": new_text})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.profile.read_text(encoding="utf-8"), new_text)

    def test_approve_unknown_request_is_not_found(self):
        response, _ = self.request("POST", "/api/approve", {"id": "42", "allowed": True})
        self.assertEqual(response.status, 404)

    def test_second_server_cannot_take_the_same_port(self):  # UI.cmd twice must not start two servers
        with self.assertRaises(OSError):
            make_server(port=self.port)

    def test_shutdown_stops_the_server(self):
        self.assertTrue(is_running(self.port))
        response, _ = self.request("POST", "/api/shutdown", {})
        self.assertEqual(response.status, 202)
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_shutdown_needs_force_while_a_job_runs(self):
        self.jobs.busy = lambda: True
        response, raw = self.request("POST", "/api/shutdown", {})
        self.assertEqual(response.status, 409)
        self.assertIn("đang chạy", json.loads(raw)["error"])
        self.assertTrue(self.thread.is_alive())
        response, _ = self.request("POST", "/api/shutdown", {"force": True})
        self.assertEqual(response.status, 202)
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_shutdown_without_csrf_header_is_refused(self):
        response, _ = self.request("POST", "/api/shutdown", headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 403)
        self.assertTrue(self.thread.is_alive())

    def test_stop_command_turns_the_server_off(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(stop(self.port), 0)
            self.thread.join(timeout=5)
            self.assertFalse(self.thread.is_alive())
            self.assertEqual(stop(self.port), 0)  # already off: nothing to do, not an error
        self.assertIn("Đã tắt", out.getvalue())
        self.assertIn("không chạy", out.getvalue())


if __name__ == "__main__":
    unittest.main()
