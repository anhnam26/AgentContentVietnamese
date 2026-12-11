import json
import subprocess
import unittest
from unittest import mock

import httpx

from agentcontent.config import ModelConfig
from agentcontent.llm import ModelError, create_model
from agentcontent.llm.base import split_thinking
from agentcontent.llm.toolcall_parser import parse_tool_calls, to_prompt_messages

TOOLS = [{"name": "web_search", "description": "Tìm kiếm", "parameters": {
    "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}]


def mock_client(handler):
    requests = []

    def wrapped(request):
        requests.append(json.loads(request.content or b"{}"))
        return handler(request)
    return httpx.Client(transport=httpx.MockTransport(wrapped)), requests


class ParserTests(unittest.TestCase):
    def test_parses_multiple_blocks(self):
        text = ('Tôi sẽ tìm.\n<tool_call>{"name": "web_search", "arguments": {"query": "bão"}}</tool_call>'
                '<tool_call>{"name": "fetch_url", "arguments": "{\\"url\\": \\"https://a.vn\\"}"}</tool_call>')
        remaining, calls = parse_tool_calls(text)
        self.assertEqual(remaining, "Tôi sẽ tìm.")
        self.assertEqual([c.name for c in calls], ["web_search", "fetch_url"])
        self.assertEqual(calls[1].arguments, {"url": "https://a.vn"})

    def test_unclosed_and_fenced_block(self):
        _, calls = parse_tool_calls('<tool_call>\n```json\n{"name": "x", "arguments": {}}\n```')
        self.assertEqual(calls[0].name, "x")
        self.assertIsNone(calls[0].error)

    def test_malformed_block_reports_error(self):
        _, calls = parse_tool_calls('<tool_call>{"name": "x", "arguments": {</tool_call>')
        self.assertIsNotNone(calls[0].error)

    def test_plain_text_has_no_calls(self):
        remaining, calls = parse_tool_calls("Xin chào")
        self.assertEqual((remaining, calls), ("Xin chào", []))

    def test_prompt_messages_embed_tools_and_results(self):
        messages = [
            {"role": "system", "content": "Bạn là agent."},
            {"role": "user", "content": "Tìm tin"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "web_search",
                                                                "arguments": {"query": "a"}}]},
            {"role": "tool", "tool_call_id": "1", "name": "web_search", "content": "kết quả"},
        ]
        wire = to_prompt_messages(messages, TOOLS)
        self.assertIn("<tools>", wire[0]["content"])
        self.assertIn("<tool_call>", wire[2]["content"])
        self.assertEqual(wire[3]["role"], "user")
        self.assertIn("<tool_response", wire[3]["content"])

    def test_split_thinking(self):
        self.assertEqual(split_thinking("<think>nghĩ</think>Trả lời"), ("Trả lời", "nghĩ"))
        self.assertEqual(split_thinking("nghĩ</think>Trả lời"), ("Trả lời", "nghĩ"))


class OllamaTests(unittest.TestCase):
    def test_native_tool_call(self):
        def handler(request):
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "web_search", "arguments": {"query": "bão số 3"}}}]},
                "done": True, "done_reason": "stop", "prompt_eval_count": 50, "eval_count": 9})
        client, requests = mock_client(handler)
        model = create_model(ModelConfig(), client)
        turn = model.chat([{"role": "user", "content": "tìm"}], tools=TOOLS)
        self.assertEqual(turn.tool_calls[0].name, "web_search")
        self.assertEqual(turn.tool_calls[0].arguments, {"query": "bão số 3"})
        self.assertEqual((turn.prompt_tokens, turn.completion_tokens), (50, 9))
        self.assertEqual(requests[0]["tools"][0]["function"]["name"], "web_search")
        self.assertFalse(requests[0]["think"])

    def test_text_tool_call_fallback_in_native_mode(self):
        def handler(request):
            return httpx.Response(200, json={"message": {"content": '<tool_call>{"name": "web_search", '
                                                         '"arguments": {"query": "x"}}</tool_call>'},
                                             "done_reason": "stop"})
        client, _ = mock_client(handler)
        turn = create_model(ModelConfig(), client).chat([{"role": "user", "content": "x"}], tools=TOOLS)
        self.assertEqual(turn.tool_calls[0].arguments, {"query": "x"})

    def test_truncated_tool_call_is_reported_as_malformed(self):
        from agentcontent.llm.base import MalformedToolCall
        body = '{"error":"llama-server returned invalid tool call arguments for \\"finish\\""}'
        client, _ = mock_client(lambda r: httpx.Response(500, text=body))
        with self.assertRaises(MalformedToolCall):
            create_model(ModelConfig(), client).chat([{"role": "user", "content": "x"}], tools=TOOLS)

    def test_prompt_mode_does_not_send_tools(self):
        client, requests = mock_client(lambda r: httpx.Response(200, json={"message": {"content": "ok"}}))
        create_model(ModelConfig(tool_mode="prompt"), client).chat([{"role": "user", "content": "x"}], tools=TOOLS)
        self.assertNotIn("tools", requests[0])
        self.assertIn("<tools>", requests[0]["messages"][0]["content"])

    def test_tool_result_message_wire_format(self):
        client, requests = mock_client(lambda r: httpx.Response(200, json={"message": {"content": "ok"}}))
        create_model(ModelConfig(), client).chat([
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "t", "arguments": {"a": 1}}]},
            {"role": "tool", "tool_call_id": "1", "name": "t", "content": "r"}], tools=TOOLS)
        wire = requests[0]["messages"]
        self.assertEqual(wire[0]["tool_calls"][0]["function"]["arguments"], {"a": 1})
        self.assertEqual(wire[1]["tool_name"], "t")

    def test_schema_and_http_error(self):
        client, requests = mock_client(lambda r: httpx.Response(500, text="boom"))
        with self.assertRaises(ModelError):
            create_model(ModelConfig(), client).chat([{"role": "user", "content": "x"}], schema={"type": "object"})
        self.assertEqual(requests[0]["format"], {"type": "object"})

    def test_malformed_json_response_is_model_error(self):
        client, _ = mock_client(lambda r: httpx.Response(200, text="<html>bad gateway</html>"))
        with self.assertRaisesRegex(ModelError, "JSON"):
            create_model(ModelConfig(), client).chat([{"role": "user", "content": "x"}])


class OpenAICompatTests(unittest.TestCase):
    def test_tool_call_with_string_arguments(self):
        def handler(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "web_search", "arguments": '{"query": "giá vàng"}'}}]}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3}})
        client, requests = mock_client(handler)
        config = ModelConfig(provider="openai", base_url="http://localhost:8080/v1", name="qwen")
        turn = create_model(config, client).chat([
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c0", "name": "t", "arguments": {"a": 1}}]},
            {"role": "tool", "tool_call_id": "c0", "name": "t", "content": "r"}], tools=TOOLS)
        self.assertEqual(turn.tool_calls[0].id, "c1")
        self.assertEqual(turn.tool_calls[0].arguments, {"query": "giá vàng"})
        self.assertEqual(requests[0]["messages"][0]["tool_calls"][0]["function"]["arguments"], '{"a": 1}')
        self.assertEqual(requests[0]["messages"][1]["tool_call_id"], "c0")

    def test_ensure_ready_and_malformed_json_errors(self):
        config = ModelConfig(provider="openai", base_url="http://localhost:8080/v1", name="qwen")
        ok_client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []})))
        create_model(config, ok_client).ensure_ready()

        bad_status = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503, text="down")))
        with self.assertRaisesRegex(ModelError, "503"):
            create_model(config, bad_status).ensure_ready()

        bad_json, _ = mock_client(lambda r: httpx.Response(200, text="not-json"))
        with self.assertRaisesRegex(ModelError, "JSON"):
            create_model(config, bad_json).chat([{"role": "user", "content": "x"}])



class EnsureReadyTests(unittest.TestCase):
    def _cold_model(self, installed):
        """Ollama refuses the first connection, then answers (as after `ollama list` started the app)."""
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(200, json={"models": [{"name": name} for name in installed]})
        config = ModelConfig(name="qwen3:4b-instruct")
        return create_model(config, client=httpx.Client(transport=httpx.MockTransport(handler)))

    def test_cold_start_does_not_pipe_output_of_the_app_it_launches(self):
        with mock.patch("agentcontent.llm.ollama.subprocess.run") as run:
            self._cold_model(["qwen3:4b-instruct"]).ensure_ready()
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_failed_download_is_a_model_error(self):
        outcomes = [None, subprocess.CalledProcessError(1, "ollama pull")]
        with mock.patch("agentcontent.llm.ollama.subprocess.run", side_effect=outcomes), mock.patch("builtins.print"):
            with self.assertRaises(ModelError):
                self._cold_model([]).ensure_ready()

    def test_timeout_http_error_and_bad_json_in_ensure_ready_are_model_errors(self):
        def raise_timeout(request):
            raise httpx.ReadTimeout("timeout", request=request)

        timeout_client = httpx.Client(transport=httpx.MockTransport(raise_timeout))
        with self.assertRaises(ModelError):
            create_model(ModelConfig(), timeout_client).ensure_ready()

        bad_status = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503, text="err")))
        with self.assertRaisesRegex(ModelError, "503"):
            create_model(ModelConfig(), bad_status).ensure_ready()

        bad_json = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="oops")))
        with self.assertRaisesRegex(ModelError, "JSON"):
            create_model(ModelConfig(), bad_json).ensure_ready()


if __name__ == "__main__":
    unittest.main()
