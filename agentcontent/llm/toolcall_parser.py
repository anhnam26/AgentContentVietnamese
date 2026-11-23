"""Prompt-based tool calling for models or servers without native tool support.

The model is asked to answer with Hermes/Qwen style blocks:
    <tool_call>{"name": "web_search", "arguments": {"query": "..."}}</tool_call>
"""

import json
import re

from agentcontent.llm.base import ToolCall, parse_arguments

BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.S)
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def render_tool_prompt(tools):
    lines = [
        "# Công cụ",
        "Bạn có thể gọi các công cụ sau. Mỗi công cụ được mô tả bằng JSON schema:",
        "<tools>",
    ]
    for tool in tools:
        lines.append(json.dumps({"name": tool["name"], "description": tool["description"],
                                 "parameters": tool["parameters"]}, ensure_ascii=False))
    lines += [
        "</tools>",
        "Để gọi công cụ, trả về một hoặc nhiều khối sau và không viết gì khác:",
        '<tool_call>{"name": "<tên công cụ>", "arguments": {<tham số>}}</tool_call>',
        "Kết quả sẽ được gửi lại trong <tool_response>. Khi không cần công cụ, trả lời bình thường.",
    ]
    return "\n".join(lines)


def parse_tool_calls(text, id_prefix="call"):
    """Return (remaining_text, [ToolCall]). Malformed blocks become calls with an error."""
    calls = []
    for index, match in enumerate(BLOCK.finditer(text or "")):
        body = FENCE.sub("", match.group(1).strip())
        if not body:
            continue
        identifier = f"{id_prefix}_{index}"
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            calls.append(ToolCall(identifier, "", {}, f"Khối tool_call không phải JSON hợp lệ: {exc}"))
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("name"), str):
            calls.append(ToolCall(identifier, "", {}, "Khối tool_call cần trường name dạng chuỗi"))
            continue
        arguments, error = parse_arguments(payload.get("arguments", payload.get("parameters")))
        calls.append(ToolCall(identifier, payload["name"], arguments, error))
    remaining = BLOCK.sub("", text or "").strip() if calls else (text or "").strip()
    return remaining, calls


def to_prompt_messages(messages, tools):
    """Rewrite canonical messages so a plain chat model sees tools and results as text."""
    result = []
    for message in messages:
        role = message["role"]
        if role == "assistant" and message.get("tool_calls"):
            blocks = [f"<tool_call>{json.dumps({'name': c['name'], 'arguments': c['arguments']}, ensure_ascii=False)}"
                      "</tool_call>" for c in message["tool_calls"]]
            result.append({"role": "assistant", "content": "\n".join(filter(None, [message.get("content"), *blocks]))})
        elif role == "tool":
            content = f"<tool_response name=\"{message.get('name', '')}\">\n{message['content']}\n</tool_response>"
            if result and result[-1]["role"] == "user" and result[-1]["content"].startswith("<tool_response"):
                result[-1]["content"] += "\n" + content
            else:
                result.append({"role": "user", "content": content})
        else:
            result.append({"role": role, "content": message.get("content", "")})
    if tools:
        prompt = render_tool_prompt(tools)
        if result and result[0]["role"] == "system":
            result[0] = {"role": "system", "content": result[0]["content"] + "\n\n" + prompt}
        else:
            result.insert(0, {"role": "system", "content": prompt})
    return result
