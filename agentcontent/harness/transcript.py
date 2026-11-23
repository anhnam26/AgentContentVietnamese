"""Append-only JSONL log of everything the agent saw and did, plus a human-readable replay."""

from datetime import datetime
import json
from pathlib import Path


class Transcript:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event, **fields):
        record = {"ts": datetime.now().isoformat(timespec="milliseconds"), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record


class NullTranscript:
    def log(self, event, **fields):
        return {"event": event, **fields}


def read_events(path):
    with Path(path).open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _short(value, limit=160):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def format_event(event):
    kind = event["event"]
    time = event["ts"][11:19]
    if kind == "phase_start":
        return f"\n{time} ══ Phase {event['phase']} ══"
    if kind == "phase_end":
        return f"{time} ══ Kết thúc {event['phase']}: {event['status']} ══"
    if kind == "model_turn":
        calls = ", ".join(f"{c['name']}({_short(c['arguments'], 80)})" for c in event.get("tool_calls", []))
        text = _short(event.get("content", ""), 120)
        tokens = f"{event.get('prompt_tokens', 0)}+{event.get('completion_tokens', 0)} tok, {event.get('latency', 0):.1f}s"
        return f"{time}  🤖 {text or ''}{' → ' + calls if calls else ''}  [{tokens}]"
    if kind == "tool_result":
        mark = "✓" if event.get("ok") else "✗"
        return f"{time}    {mark} {event['name']}: {_short(event.get('content', ''))}"
    if kind == "error":
        return f"{time}  ⚠ {event.get('message', '')}"
    return f"{time}  {kind}: {_short({k: v for k, v in event.items() if k not in {'ts', 'event'}})}"
