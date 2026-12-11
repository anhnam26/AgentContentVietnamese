"""Adapter for OpenAI-compatible chat servers: llama.cpp server, LM Studio, vLLM, Ollama /v1."""

import json
import time

import httpx

from agentcontent.llm.base import AssistantTurn, ModelError, ToolCall, parse_arguments, split_thinking, tool_specs
from agentcontent.llm.toolcall_parser import parse_tool_calls, to_prompt_messages


class OpenAICompatModel:
    def __init__(self, config, client=None):
        self.config = config
        self.name = config.name
        self.base_url = config.base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self.client = client or httpx.Client(trust_env=False, timeout=config.timeout_seconds, headers=headers)
        self._calls = 0

    def ensure_ready(self, pull=True):
        try:
            response = self.client.get(self.base_url + "/models", timeout=10)
        except httpx.HTTPError as exc:
            raise ModelError(f"Không kết nối được server {self.base_url}: {exc}") from exc
        if response.status_code != 200:
            raise ModelError(f"Server trả HTTP {response.status_code} khi liệt kê model")

    @staticmethod
    def _wire_messages(messages):
        wire = []
        for message in messages:
            item = {"role": message["role"], "content": message.get("content") or ""}
            if message.get("tool_calls"):
                item["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                    "name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                    for c in message["tool_calls"]]
            if message["role"] == "tool":
                item["tool_call_id"] = message.get("tool_call_id", "")
            wire.append(item)
        return wire

    def chat(self, messages, *, tools=None, schema=None, temperature=None, max_tokens=None):
        native = self.config.tool_mode == "native"
        if tools and not native:
            messages = to_prompt_messages(messages, tools)
        body = {
            "model": self.name,
            "messages": self._wire_messages(messages),
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.config.max_tokens,
        }
        if tools and native:
            body["tools"] = tool_specs(tools)
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}
        started = time.monotonic()
        try:
            response = self.client.post(self.base_url + "/chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise ModelError(f"Server lỗi kết nối: {exc}") from exc
        if response.status_code != 200:
            raise ModelError(f"Server HTTP {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelError("Server trả về JSON không hợp lệ") from exc
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError) as exc:
            raise ModelError("Phản hồi không có choices") from exc
        message = choice.get("message") or {}
        content, thinking = split_thinking(message.get("content") or "")
        thinking = "\n".join(filter(None, [message.get("reasoning_content") or "", thinking]))
        self._calls += 1
        calls = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            arguments, error = parse_arguments(function.get("arguments"))
            calls.append(ToolCall(raw.get("id") or f"call_{self._calls}_{index}", function.get("name", ""),
                                  arguments, error))
        if not calls and tools:
            content, calls = parse_tool_calls(content, id_prefix=f"call_{self._calls}")
        usage = data.get("usage") or {}
        return AssistantTurn(
            content=content, tool_calls=calls, thinking=thinking,
            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
            latency=time.monotonic() - started, finish_reason=choice.get("finish_reason") or "",
        )
