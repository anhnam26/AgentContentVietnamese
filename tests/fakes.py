"""Scripted fake model for harness tests: returns predefined turns in order."""

from agentcontent.llm.base import AssistantTurn, ToolCall


def call(name, arguments=None, error=None):
    return ToolCall(f"c_{name}", name, arguments or {}, error)


class ScriptedModel:
    name = "scripted"

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def chat(self, messages, *, tools=None, schema=None, temperature=None, max_tokens=None):
        self.seen.append({"messages": [dict(m) for m in messages], "tools": tools, "schema": schema})
        if not self.turns:
            return AssistantTurn(content="(hết kịch bản)")
        turn = self.turns.pop(0)
        if callable(turn):
            turn = turn(messages)
        if isinstance(turn, str):
            return AssistantTurn(content=turn, prompt_tokens=10, completion_tokens=5)
        if isinstance(turn, ToolCall):
            turn = [turn]
        return AssistantTurn(tool_calls=list(turn), prompt_tokens=10, completion_tokens=5)
