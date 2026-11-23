"""Model-agnostic chat interface used by the harness.

Messages use one canonical shape regardless of backend:
    {"role": "system" | "user" | "assistant" | "tool", "content": str,
     "tool_calls": [{"id", "name", "arguments"}],        # assistant only
     "tool_call_id": str, "name": str}                    # tool only
Each adapter converts to and from its server's wire format.
"""

from dataclasses import dataclass, field
import json
import re
from typing import Protocol


class ModelError(RuntimeError):
    """The model server failed or returned an unusable response."""


class MalformedToolCall(ModelError):
    """The server could not parse the tool call the model generated (often cut off mid-JSON).
    The agent loop treats this like any invalid tool call and asks the model to try again."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict = field(default_factory=dict)
    error: str | None = None  # set when the call could not be parsed; the harness reports it back

    def as_message_part(self):
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass
class AssistantTurn:
    content: str = ""
    tool_calls: list = field(default_factory=list)
    thinking: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency: float = 0.0
    finish_reason: str = ""

    def as_message(self):
        message = {"role": "assistant", "content": self.content}
        valid = [call.as_message_part() for call in self.tool_calls if call.error is None]
        if valid:
            message["tool_calls"] = valid
        return message


class ChatModel(Protocol):
    name: str

    def chat(self, messages, *, tools=None, schema=None, temperature=None, max_tokens=None) -> AssistantTurn:
        ...


THINK_BLOCK = re.compile(r"<think>(.*?)</think>", re.S)


def split_thinking(text):
    """Separate <think>...</think> blocks some models leave in the content."""
    text = text or ""
    thoughts = [match.strip() for match in THINK_BLOCK.findall(text)]
    content = THINK_BLOCK.sub("", text)
    if "</think>" in content:  # opening tag was in the prompt template
        head, _, content = content.partition("</think>")
        thoughts.insert(0, head.strip())
    return content.strip(), "\n".join(filter(None, thoughts))


def tool_specs(tools):
    """OpenAI-style function specs shared by Ollama and OpenAI-compatible servers."""
    return [{"type": "function", "function": {
        "name": tool["name"], "description": tool["description"], "parameters": tool["parameters"],
    }} for tool in tools or []]


def parse_arguments(value):
    if isinstance(value, dict):
        return value, None
    if value in (None, ""):
        return {}, None
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as exc:
        return {}, f"arguments không phải JSON hợp lệ: {exc}"
    if not isinstance(parsed, dict):
        return {}, "arguments phải là một JSON object"
    return parsed, None
