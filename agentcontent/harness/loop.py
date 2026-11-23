"""The agent loop: model → tool calls → permission check → execute → observation → model ...

One `Agent.run()` call is one task (a workflow phase or a chat turn). It stops when the model calls
`finish` with output that passes the caller's validator, when it answers in plain text (if allowed),
or when the step/time budget runs out.
"""

from dataclasses import dataclass, field
import json
import time
from typing import Callable

from agentcontent.harness.context import ContextManager
from agentcontent.harness.permissions import PermissionPolicy
from agentcontent.harness.registry import ToolError, ToolResult, validate
from agentcontent.harness.transcript import NullTranscript
from agentcontent.llm.base import MalformedToolCall, ModelError

FINISH = "finish"


def text_json(text):
    """Return the JSON object written in a plain text answer (optionally in a code fence), or None."""
    if not text or "{" not in text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


@dataclass
class ToolContext:
    """Everything a tool may need. Tools receive it as their first argument."""
    workspace: object = None
    profile: object = None
    config: object = None
    model: object = None
    services: dict = field(default_factory=dict)  # shared clients: web, archive, notes ...
    state: dict = field(default_factory=dict)     # scratch state shared across tools in a run


@dataclass
class AgentResult:
    status: str               # finished | answered | max_steps | timeout | error
    output: object = None
    messages: list = field(default_factory=list)
    steps: int = 0
    tool_calls: int = 0
    invalid_tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    error: str = ""

    @property
    def ok(self):
        return self.status in {"finished", "answered"}

    def stats(self):
        return {key: getattr(self, key) for key in (
            "status", "steps", "tool_calls", "invalid_tool_calls", "prompt_tokens", "completion_tokens",
            "seconds", "error")}


class Agent:
    def __init__(self, model, registry, *, harness_config, num_ctx, context=None, transcript=None,
                 permissions=None, on_event: Callable | None = None):
        self.model = model
        self.registry = registry
        self.config = harness_config
        self.ctx = context or ToolContext()
        self.transcript = transcript or NullTranscript()
        self.permissions = permissions or PermissionPolicy()
        self.on_event = on_event or (lambda record: None)
        self.window = ContextManager(num_ctx, harness_config.max_observation_chars,
                                     harness_config.keep_recent_tool_results, self.ctx.workspace)

    def _log(self, event, **fields):
        self.on_event(self.transcript.log(event, **fields))

    def _finish_spec(self, schema, description):
        return {"name": FINISH, "description": description or "Nộp kết quả cuối cùng khi đã hoàn thành nhiệm vụ.",
                "parameters": schema or {"type": "object", "properties": {"result": {"type": "string"}},
                                         "required": ["result"]}}

    def run(self, system, user, *, tools=None, finish_schema=None, finish_description="",
            validator: Callable | None = None, require_finish=True, max_steps=None, messages=None):
        """Run one task.

        tools: tool names allowed in this task (None = all registered tools).
        finish_schema: JSON schema of the `finish` arguments; required output shape.
        validator(output) -> list[str]: phase gate; errors are sent back so the model can fix them.
        require_finish: if False, a plain text answer ends the task (chat mode).
        messages: continue an existing conversation (chat mode); system/user are appended.
        """
        started = time.monotonic()
        max_steps = max_steps or self.config.max_steps
        names = self.registry.names() if tools is None else [n for n in tools if n in self.registry]
        specs = self.registry.specs(names) + ([self._finish_spec(finish_schema, finish_description)]
                                              if require_finish else [])
        history = list(messages or [])
        if system and not (history and history[0]["role"] == "system"):
            history.insert(0, {"role": "system", "content": system})
        history.append({"role": "user", "content": user})
        result = AgentResult(status="max_steps", messages=history)
        nudges = 0

        for step in range(1, max_steps + 1):
            if time.monotonic() - started > self.config.time_budget_seconds:
                result.status = "timeout"
                break
            result.steps = step
            history[:] = self.window.compact(history)
            try:
                turn = self.model.chat(history, tools=specs)
            except MalformedToolCall as exc:
                result.invalid_tool_calls += 1
                self._log("error", message=str(exc))
                if result.invalid_tool_calls > self.config.max_retries + 2:
                    result.status, result.error = "error", str(exc)
                    break
                history.append({"role": "user", "content": (
                    "Lệnh gọi công cụ vừa rồi bị lỗi JSON, có thể do quá dài. Gọi lại, viết tham số ngắn gọn hơn.")})
                continue
            except ModelError as exc:
                result.status, result.error = "error", str(exc)
                self._log("error", message=str(exc))
                break
            result.prompt_tokens += turn.prompt_tokens
            result.completion_tokens += turn.completion_tokens
            self._log("model_turn", step=step, content=turn.content, thinking=turn.thinking,
                      tool_calls=[{"name": c.name, "arguments": c.arguments, "error": c.error}
                                  for c in turn.tool_calls],
                      prompt_tokens=turn.prompt_tokens, completion_tokens=turn.completion_tokens,
                      latency=round(turn.latency, 2), finish_reason=turn.finish_reason)
            history.append(turn.as_message())

            if not turn.tool_calls:
                if not require_finish and turn.content:
                    result.status, result.output = "answered", turn.content
                    break
                answer = text_json(turn.content) if require_finish else None
                if answer is not None:
                    # Small models often write the final JSON as text instead of calling `finish`.
                    # Accept it when it passes the same checks a real `finish` call would.
                    output, errors = self._check_finish(specs[-1]["parameters"], validator, answer)
                    self._log("text_finish", ok=not errors, errors=errors)
                    if not errors:
                        result.status, result.output = "finished", output
                        break
                    result.invalid_tool_calls += 1
                    history.append({"role": "user", "content": (
                        f"Kết quả chưa đạt yêu cầu, hãy sửa rồi gọi `{FINISH}`:\n- " + "\n- ".join(errors))})
                    continue
                nudges += 1
                if nudges > self.config.max_retries + 1:
                    result.status, result.error = "error", "Model không gọi công cụ hoặc finish"
                    break
                history.append({"role": "user", "content": (
                    "Bạn chưa gọi công cụ nào. Hãy tiếp tục bằng cách gọi một công cụ, hoặc gọi "
                    f"`{FINISH}` với kết quả đúng định dạng nếu đã xong.")})
                continue

            parse_errors = []
            finished = False
            for call in turn.tool_calls:
                result.tool_calls += 1
                if call.error is not None:
                    result.invalid_tool_calls += 1
                    parse_errors.append(f"{call.name or 'tool_call'}: {call.error}")
                    continue
                if call.name == FINISH and require_finish:
                    output, errors = self._check_finish(specs[-1]["parameters"], validator, call.arguments)
                    if errors:
                        result.invalid_tool_calls += 1
                        self._tool_message(history, call, ToolResult(False, "Kết quả chưa đạt yêu cầu:\n- "
                                                                     + "\n- ".join(errors)))
                        continue
                    self._tool_message(history, call, ToolResult(True, "Đã nhận kết quả."))
                    result.status, result.output, finished = "finished", output, True
                    break
                outcome, invalid = self._execute(call, names)
                result.invalid_tool_calls += invalid
                self._tool_message(history, call, outcome)
            if parse_errors:
                history.append({"role": "user", "content": "Lỗi định dạng khi gọi công cụ, hãy gọi lại cho đúng:\n- "
                                + "\n- ".join(parse_errors)})
            if finished:
                break

        result.seconds = round(time.monotonic() - started, 2)
        return result

    @staticmethod
    def _check_finish(schema, validator, arguments):
        output, errors = validate(schema, arguments)
        if not errors and validator is not None:
            errors = list(validator(output) or [])
        return output, errors

    def _execute(self, call, allowed):
        """Return (ToolResult, invalid) where invalid marks a malformed call by the model."""
        tool = self.registry.get(call.name)
        if tool is None or call.name not in allowed:
            available = ", ".join(allowed + [FINISH])
            return ToolResult(False, f"Không có công cụ '{call.name}' trong bước này. Công cụ hợp lệ: {available}"), True
        arguments, errors = validate(tool.parameters, call.arguments)
        if errors:
            return ToolResult(False, "Tham số không hợp lệ: " + "; ".join(errors)
                              + f". Schema: {json.dumps(tool.parameters, ensure_ascii=False)}"), True
        allowed_by_policy, reason = self.permissions.check(tool, arguments)
        if not allowed_by_policy:
            return ToolResult(False, reason), False
        started = time.monotonic()
        try:
            outcome = ToolResult.coerce(tool.handler(self.ctx, **arguments))
        except ToolError as exc:
            outcome = ToolResult(False, str(exc))
        except Exception as exc:  # a tool bug must not kill the run; the model sees the error
            outcome = ToolResult(False, f"Công cụ gặp lỗi {type(exc).__name__}: {exc}")
        outcome.duration = round(time.monotonic() - started, 2)
        return outcome, False

    def _tool_message(self, history, call, outcome):
        content = self.window.observation(outcome.content)
        if not outcome.ok and not content.startswith("Lỗi"):
            content = "Lỗi: " + content
        history.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content})
        self._log("tool_result", name=call.name, ok=outcome.ok, content=content[:2000],
                  duration=outcome.duration, artifacts=outcome.artifacts)
