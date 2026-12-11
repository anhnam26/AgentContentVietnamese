"""Ollama native /api/chat adapter with tool calling, JSON-schema output and Qwen3 think control."""

import subprocess
import time

import httpx

from agentcontent.llm.base import AssistantTurn, MalformedToolCall, ModelError, ToolCall, parse_arguments, split_thinking, tool_specs
from agentcontent.llm.toolcall_parser import parse_tool_calls, to_prompt_messages


class OllamaModel:
    def __init__(self, config, client=None):
        self.config = config
        self.name = config.name
        self.base_url = config.base_url.rstrip("/")
        self.client = client or httpx.Client(trust_env=False, timeout=config.timeout_seconds)
        self._calls = 0

    # -- setup -----------------------------------------------------------------
    def ensure_ready(self, pull=True):
        """Start the Ollama app if needed and pull the model when it is missing."""
        try:
            response = self.client.get(self.base_url + "/api/tags", timeout=10)
        except httpx.ConnectError:
            try:
                # `ollama list` starts the app, which inherits our handles: with pipes run() would wait on it forever
                subprocess.run(["ollama", "list"], check=True, timeout=60, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ModelError("Không kết nối được Ollama. Hãy cài và mở Ollama.") from exc
            try:
                response = self.client.get(self.base_url + "/api/tags", timeout=10)
            except httpx.HTTPError as exc:
                raise ModelError(f"Không kết nối được Ollama sau khi khởi động: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ModelError(f"Lỗi khi kiểm tra Ollama: {exc}") from exc
        if response.status_code != 200:
            raise ModelError(f"Ollama trả HTTP {response.status_code} khi liệt kê model")
        try:
            models = response.json().get("models", [])
        except ValueError as exc:
            raise ModelError("Ollama trả về JSON không hợp lệ khi liệt kê model") from exc
        installed = {item["name"] for item in models}
        if self.name not in installed and f"{self.name}:latest" not in installed:
            if not pull:
                raise ModelError(f"Ollama chưa có model {self.name}")
            print(f"Đang tải {self.name} qua Ollama...", flush=True)
            try:
                subprocess.run(["ollama", "pull", self.name], check=True, timeout=7200)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ModelError(f"Không tải được {self.name}. Kiểm tra Internet rồi thử: ollama pull {self.name}") from exc

    # -- wire format -----------------------------------------------------------
    @staticmethod
    def _wire_messages(messages):
        wire = []
        for message in messages:
            item = {"role": message["role"], "content": message.get("content") or ""}
            if message.get("tool_calls"):
                item["tool_calls"] = [{"function": {"name": c["name"], "arguments": c["arguments"]}}
                                      for c in message["tool_calls"]]
            if message["role"] == "tool" and message.get("name"):
                item["tool_name"] = message["name"]
            wire.append(item)
        return wire

    def chat(self, messages, *, tools=None, schema=None, temperature=None, max_tokens=None):
        native = self.config.tool_mode == "native"
        if tools and not native:
            messages = to_prompt_messages(messages, tools)
        body = {
            "model": self.name,
            "messages": self._wire_messages(messages),
            "stream": False,
            "think": self.config.think,
            "keep_alive": "10m",
            "options": {
                "num_ctx": self.config.num_ctx,
                "num_predict": max_tokens or self.config.max_tokens,
                "temperature": self.config.temperature if temperature is None else temperature,
            },
        }
        if tools and native:
            body["tools"] = tool_specs(tools)
        if schema is not None:
            body["format"] = schema
        started = time.monotonic()
        try:
            response = self.client.post(self.base_url + "/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise ModelError(f"Ollama lỗi kết nối: {exc}") from exc
        if response.status_code == 400 and tools and native and "does not support tools" in response.text:
            raise ModelError(f"{self.name} không hỗ trợ tool calling native; đặt tool_mode = \"prompt\"")
        if response.status_code == 500 and "invalid tool call arguments" in response.text:
            raise MalformedToolCall(f"Ollama HTTP 500: {response.text[:300]}")
        if response.status_code != 200:
            raise ModelError(f"Ollama HTTP {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelError("Ollama trả về JSON không hợp lệ") from exc
        message = data.get("message") or {}
        content, thinking = split_thinking(message.get("content", ""))
        thinking = "\n".join(filter(None, [message.get("thinking", ""), thinking]))
        self._calls += 1
        calls = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            arguments, error = parse_arguments(function.get("arguments"))
            calls.append(ToolCall(f"call_{self._calls}_{index}", function.get("name", ""), arguments, error))
        if not calls and tools:
            # Qwen sometimes writes <tool_call> as text even in native mode; accept it.
            content, calls = parse_tool_calls(content, id_prefix=f"call_{self._calls}")
        return AssistantTurn(
            content=content, tool_calls=calls, thinking=thinking,
            prompt_tokens=data.get("prompt_eval_count", 0), completion_tokens=data.get("eval_count", 0),
            latency=time.monotonic() - started, finish_reason=data.get("done_reason", ""),
        )

    def unload(self):
        """Ask Ollama to free the model's memory now (used between models in evaluation)."""
        try:
            self.client.post(self.base_url + "/api/generate", json={"model": self.name, "keep_alive": 0}, timeout=30)
        except httpx.HTTPError:
            pass
