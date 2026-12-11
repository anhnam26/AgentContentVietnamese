from pathlib import Path
import tempfile
import unittest

from agentcontent.config import HarnessConfig
from agentcontent.harness import (Agent, PermissionPolicy, ToolContext, ToolError, ToolRegistry, ToolResult,
                                  Transcript, Workspace)
from agentcontent.harness.context import COMPACT_MARK, ContextManager
from agentcontent.harness.registry import validate
from agentcontent.harness.transcript import format_event, read_events
from tests.fakes import ScriptedModel, call


def make_registry():
    registry = ToolRegistry()

    @registry.tool("add", "Cộng hai số", {"type": "object", "properties": {
        "a": {"type": "integer"}, "b": {"type": "integer", "default": 1}}, "required": ["a"]})
    def add(ctx, a, b):
        ctx.state.setdefault("adds", []).append(a + b)
        return {"sum": a + b}

    @registry.tool("broken", "Luôn lỗi")
    def broken(ctx):
        raise RuntimeError("hỏng")

    @registry.tool("expected_fail", "Lỗi dự kiến")
    def expected_fail(ctx):
        raise ToolError("không tìm thấy")

    @registry.tool("post", "Đăng bài", side_effect="external")
    def post(ctx):
        return "đã đăng"

    @registry.tool("big", "Kết quả dài")
    def big(ctx):
        return ToolResult(True, "x" * 10_000)
    return registry


class ValidateTests(unittest.TestCase):
    def test_coerces_and_fills_defaults(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}, "tags": {"type": "array",
                  "items": {"type": "string"}}, "flag": {"type": "boolean", "default": False}}, "required": ["n"]}
        value, errors = validate(schema, {"n": "3", "tags": "a"})
        self.assertEqual(errors, [])
        self.assertEqual(value, {"n": 3, "tags": ["a"], "flag": False})

    def test_reports_missing_enum_and_range(self):
        schema = {"type": "object", "required": ["k", "m"], "properties": {
            "k": {"type": "string", "enum": ["a", "b"]}, "m": {"type": "integer", "minimum": 1}}}
        _, errors = validate(schema, {"k": "z", "m": 0})
        self.assertEqual(len(errors), 2)
        _, errors = validate(schema, {})
        self.assertEqual(len(errors), 2)


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Workspace(self.tmp.name, "run1")
        self.transcript = Transcript(self.workspace.path("transcript.jsonl"))

    def agent(self, turns, **kwargs):
        model = ScriptedModel(turns)
        agent = Agent(model, make_registry(), harness_config=HarnessConfig(max_steps=6, max_observation_chars=500),
                      num_ctx=8192, context=ToolContext(workspace=self.workspace), transcript=self.transcript, **kwargs)
        return agent, model

    def test_tool_then_finish(self):
        agent, model = self.agent([call("add", {"a": "2"}), call("finish", {"result": "3"})])
        result = agent.run("sys", "tính", tools=["add"])
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.output, {"result": "3"})
        self.assertEqual(agent.ctx.state["adds"], [3])
        tool_message = model.seen[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertIn('"sum": 3', tool_message["content"])
        self.assertEqual([t["name"] for t in model.seen[0]["tools"]], ["add", "finish"])

    def test_unknown_tool_and_bad_args_are_reported_back(self):
        agent, model = self.agent([call("post"), call("add", {"b": 2}), call("finish", {"result": "x"})])
        result = agent.run("sys", "go", tools=["add"])
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.invalid_tool_calls, 2)
        self.assertIn("Không có công cụ 'post'", model.seen[1]["messages"][-1]["content"])
        self.assertIn("thiếu arguments.a", model.seen[2]["messages"][-1]["content"])

    def test_malformed_tool_call_from_server_is_retried(self):
        from agentcontent.llm.base import MalformedToolCall

        def broken(_):
            raise MalformedToolCall("invalid tool call arguments")
        agent, model = self.agent([broken, call("finish", {"result": "ok"})])
        result = agent.run("sys", "go")
        self.assertEqual((result.status, result.invalid_tool_calls), ("finished", 1))
        self.assertIn("lỗi JSON", model.seen[1]["messages"][-1]["content"])

    def test_tool_exceptions_do_not_crash(self):
        agent, model = self.agent([[call("broken"), call("expected_fail")], call("finish", {"result": "ok"})])
        result = agent.run("sys", "go")
        self.assertTrue(result.ok)
        messages = model.seen[1]["messages"]
        self.assertIn("RuntimeError", messages[-2]["content"])
        self.assertIn("không tìm thấy", messages[-1]["content"])

    def test_validator_gate_forces_retry(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        agent, model = self.agent([call("finish", {"n": 1}), call("finish", {"n": 5})])
        result = agent.run("sys", "go", finish_schema=schema, validator=lambda out: [] if out["n"] > 3 else ["n quá nhỏ"])
        self.assertEqual(result.output, {"n": 5})
        self.assertIn("n quá nhỏ", model.seen[1]["messages"][-1]["content"])

    def test_external_tool_needs_permission(self):
        agent, model = self.agent([call("post"), call("finish", {"result": "x"})])
        agent.run("sys", "go")
        self.assertIn("chưa được cho phép", model.seen[1]["messages"][-1]["content"])
        agent, model = self.agent([call("post"), call("finish", {"result": "x"})],
                                  permissions=PermissionPolicy(approver=lambda tool, args: True))
        agent.run("sys", "go")
        self.assertIn("đã đăng", model.seen[1]["messages"][-1]["content"])

    def test_text_answer_in_chat_mode_and_nudge_in_task_mode(self):
        agent, _ = self.agent(["Xin chào"])
        self.assertEqual(agent.run("sys", "hi", require_finish=False).output, "Xin chào")
        agent, model = self.agent(["tôi nghĩ...", call("finish", {"result": "x"})])
        self.assertTrue(agent.run("sys", "go").ok)
        self.assertIn("chưa gọi công cụ", model.seen[1]["messages"][-1]["content"])

    def test_json_written_as_text_counts_as_finish_when_valid(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}

        def gate(out):
            return [] if out["n"] > 3 else ["n quá nhỏ"]
        agent, model = self.agent(['Kết quả:\n```json\n{"n": 1}\n```', 'Đây: {"n": 7}'])
        result = agent.run("sys", "go", finish_schema=schema, validator=gate)
        self.assertEqual((result.status, result.output), ("finished", {"n": 7}))
        self.assertEqual(result.invalid_tool_calls, 1)
        feedback = model.seen[1]["messages"][-1]
        self.assertEqual(feedback["role"], "user")
        self.assertIn("n quá nhỏ", feedback["content"])

    def test_parse_error_goes_back_as_user_message(self):
        agent, model = self.agent([call("", error="JSON hỏng"), call("finish", {"result": "x"})])
        result = agent.run("sys", "go")
        self.assertEqual(result.invalid_tool_calls, 1)
        self.assertEqual(model.seen[1]["messages"][-1]["role"], "user")

    def test_max_steps(self):
        agent, _ = self.agent([call("add", {"a": 1})] * 10)
        self.assertEqual(agent.run("sys", "go").status, "max_steps")

    def test_long_observation_truncated_and_saved(self):
        agent, model = self.agent([call("big"), call("finish", {"result": "x"})])
        agent.run("sys", "go")
        content = model.seen[1]["messages"][-1]["content"]
        self.assertLess(len(content), 700)
        self.assertTrue(list(self.workspace.dir.glob("blobs/*.txt")))

    def test_transcript_and_replay(self):
        agent, _ = self.agent([call("add", {"a": 1}), call("finish", {"result": "x"})])
        agent.run("sys", "go")
        events = read_events(self.workspace.path("transcript.jsonl"))
        self.assertEqual([e["event"] for e in events], ["model_turn", "tool_result", "model_turn", "tool_result"])
        self.assertTrue(all(format_event(e) for e in events))


class ContextTests(unittest.TestCase):
    def test_compacts_old_tool_results(self):
        window = ContextManager(num_ctx=3000, keep_recent=2, reserve_tokens=500)
        messages = [{"role": "system", "content": "s"}]
        for index in range(6):
            messages.append({"role": "tool", "content": f"kết quả {index} " + "y" * 3000})
        compacted = window.compact(messages)
        stubs = [m for m in compacted if m["content"].startswith(COMPACT_MARK)]
        self.assertGreaterEqual(len(stubs), 4)
        self.assertFalse(compacted[-1]["content"].startswith(COMPACT_MARK))


class WorkspaceTests(unittest.TestCase):
    def test_rejects_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Workspace(tmp, "r")
            with self.assertRaises(ValueError):
                workspace.path("../outside.txt")
            workspace.write_json("a/b.json", {"x": 1})
            self.assertEqual(workspace.read_json("a/b.json"), {"x": 1})
            self.assertTrue(Path(workspace.dir / "a/b.json").exists())


if __name__ == "__main__":
    unittest.main()
