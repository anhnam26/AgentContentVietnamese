import contextlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from agentcontent import cli, evaluation, session, tiktok_auth, workflow
from agentcontent.__main__ import main
from agentcontent.config import AgentConfig, PathConfig
from agentcontent.harness.transcript import Transcript
from agentcontent.llm import ModelError
from agentcontent.ui import server as ui_server


class CliTests(unittest.TestCase):
    def test_all_modules_import_and_help_works(self):
        import agentcontent.cli  # noqa: F401  (catches syntax errors in command code)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit) as raised:
            main(["run", "--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--from", buffer.getvalue())

    def test_replay_missing_run(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["replay", "khong-ton-tai"]), 1)

    def test_replay_formats_existing_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Transcript(Path(tmp) / "run-demo" / "transcript.jsonl")
            transcript.log("phase_start", phase="research")
            transcript.log("phase_end", phase="research", status="finished")
            transcript.log("error", message="Mất kết nối")
            cfg = AgentConfig(paths=PathConfig(runs=tmp))
            buffer = io.StringIO()
            with mock.patch.object(cli, "load_agent_config", return_value=cfg), contextlib.redirect_stdout(buffer):
                code = main(["replay", "run-demo"])
        self.assertEqual(code, 0)
        out = buffer.getvalue()
        self.assertIn("Phase research", out)
        self.assertIn("Mất kết nối", out)

    def test_run_handles_model_error_and_skips_model_check_for_publish(self):
        buffer = io.StringIO()
        with (
            mock.patch.object(session, "open_session", side_effect=ModelError("Ollama chưa chạy")),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["run", "--topic", "giá vàng"])
        self.assertEqual(code, 1)
        self.assertIn("Ollama chưa chạy", buffer.getvalue())

        logged = []
        fake_session = SimpleNamespace(
            model=SimpleNamespace(name="qwen3:4b-instruct"),
            profile=SimpleNamespace(channel=SimpleNamespace(name="Kênh thử")),
            workspace=SimpleNamespace(dir=Path("runs/agent/r1"), run_id="r1"),
            log=lambda event, **kw: logged.append((event, kw)),
        )
        fake_wf = mock.Mock()
        fake_wf.run.return_value = [{"topic": "giá vàng", "status": "ok", "dir": "topic-1"}]
        buffer = io.StringIO()
        with (
            mock.patch.object(session, "open_session", return_value=fake_session) as mocked_open,
            mock.patch.object(workflow, "Workflow", return_value=fake_wf),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["run", "--run-id", "r1", "--from", "publish"])
        self.assertEqual(code, 0)
        mocked_open.assert_called_once_with("r1", ensure_model=False)
        self.assertIn("replay r1", buffer.getvalue())

    def test_run_reports_workflow_failure_and_resume_command(self):
        logged = []
        fake_session = SimpleNamespace(
            model=SimpleNamespace(name="qwen3:4b-instruct"),
            profile=SimpleNamespace(channel=SimpleNamespace(name="Kênh thử")),
            workspace=SimpleNamespace(dir=Path("runs/agent/r2"), run_id="r2"),
            log=lambda event, **kw: logged.append((event, kw)),
        )
        fake_wf = mock.Mock()
        fake_wf.run.side_effect = RuntimeError("Thiếu nguồn báo")
        buffer = io.StringIO()
        with (
            mock.patch.object(session, "open_session", return_value=fake_session),
            mock.patch.object(workflow, "Workflow", return_value=fake_wf),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["run", "--run-id", "r2"])
        self.assertEqual(code, 1)
        self.assertEqual(logged[0][0], "error")
        self.assertIn("--run-id r2", buffer.getvalue())

    def test_eval_empty_tasks_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AgentConfig(paths=PathConfig(runs=tmp, eval_tasks=str(Path(tmp) / "tasks")))
            buffer = io.StringIO()
            with mock.patch.object(cli, "load_agent_config", return_value=cfg), contextlib.redirect_stdout(buffer):
                code = main(["eval"])
            self.assertEqual(code, 1)
            self.assertIn("--snapshot", buffer.getvalue())

            buffer = io.StringIO()
            with (
                mock.patch.object(cli, "load_agent_config", return_value=cfg),
                mock.patch.object(evaluation, "snapshot", return_value=["t1.json"]),
                contextlib.redirect_stdout(buffer),
            ):
                code = main(["eval", "--snapshot", "run-1"])
            self.assertEqual(code, 0)
            self.assertIn("Đã lưu 1 task", buffer.getvalue())

    def test_tiktok_login_success_and_error(self):
        token = {"access_token": "tok", "scope": "video.upload", "refresh_expires_in": 86400 * 30}
        buffer = io.StringIO()
        with (
            mock.patch.object(tiktok_auth, "login", return_value=token),
            mock.patch.object(tiktok_auth, "display_name", return_value="TinNhanh60s"),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["tiktok-login"])
        self.assertEqual(code, 0)
        self.assertIn("TinNhanh60s", buffer.getvalue())
        self.assertIn("30 ngày", buffer.getvalue())

        buffer = io.StringIO()
        with (
            mock.patch.object(tiktok_auth, "login", side_effect=tiktok_auth.TikTokAuthError("Thiếu khóa")),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["tiktok-login"])
        self.assertEqual(code, 1)
        self.assertIn("Thiếu khóa", buffer.getvalue())

    def test_ui_stop_and_port_in_use(self):
        with mock.patch.object(ui_server, "stop", return_value=0) as mocked_stop:
            code = main(["ui", "--stop", "--port", "8766", "--force"])
        self.assertEqual(code, 0)
        mocked_stop.assert_called_once_with(port=8766, force=True)

        buffer = io.StringIO()
        with (
            mock.patch.object(ui_server, "serve", side_effect=OSError("Address already in use")),
            contextlib.redirect_stdout(buffer),
        ):
            code = main(["ui", "--port", "8765", "--no-browser"])
        self.assertEqual(code, 1)
        self.assertIn("8766", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
