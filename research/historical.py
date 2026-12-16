"""Reconstruct the accepted Write snapshot from structured output before Verify started."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from agentcontent.config import load_profile
from agentcontent.evaluation import load_tasks, slug
from agentcontent.harness.registry import validate
from agentcontent.paired import fingerprint, match_lines, sourced
from agentcontent.tools.verify import SCRIPT_SCHEMA, spoken_text, estimate_seconds
from agentcontent.workflow import tidy_script
from research.experiment import dump, read

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = "20261208-132652-9b48b8"
PILOT = "20261123-202202-b02724"
LIVE_RUNS = ("20261123-200810-1bb0db", "20261208-130944-25a834")


def events(folder):
    return [json.loads(line) for line in (folder / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]


def recover(log, tags):
    """Only reconstruct drafts explicitly accepted before Verify. Never infer truncated JSON."""
    stage = None
    initial, extra = [], []
    for i, event in enumerate(log, 1):
        if event["event"] == "phase_start":
            stage = event["phase"]
        if event["event"] == "structured_output" and event["phase"] == "write":
            if stage not in {"write", "verify"}:
                raise ValueError("Unattributed model call")
            (initial if stage == "write" else extra).append((i, event))
    winners = [(i, ev) for i, ev in initial if ev["ok"]]
    if len(winners) != 1 or winners[0] != initial[-1]:
        raise ValueError("No unique accepted initial draft in this archive")
    i, accepted = winners[0]
    raw, errors = validate(SCRIPT_SCHEMA, json.loads(accepted["content"]))
    if errors:
        raise ValueError(errors)
    script = tidy_script(raw, keep_tags=tags)

    def cost(calls):
        return sum(e["prompt_tokens"] + e["completion_tokens"] for _, e in calls)

    return script, {"draft_event_line": i, "draft_sha256": fingerprint(script), "write_calls": len(initial),
                    "rewrite_calls": len(extra), "write_tokens": cost(initial), "rewrite_tokens": cost(extra)}


def comparison(folder, task, row, profile):
    log = events(folder)
    w, meta = recover(log, profile.publish.hashtags)
    topic = folder / "topic-1"
    for field in ["topic", "research", "sources", "notes"]:
        if read(topic / f"{field}.json") != task[field]:
            raise ValueError(f"Task snapshot drift in {field}")
    verified = read(topic / "verified.json") if (topic / "verified.json").exists() else None
    v = verified["script"] if verified else None
    if v != row.get("final_script") or row["completed"] != bool(v):
        raise ValueError("Final output differs from report")
    phases = {e["phase"]: e["seconds"] for e in log if e["event"] == "phase_end"}
    if meta["write_tokens"] + meta["rewrite_tokens"] != row["tokens"]:
        raise ValueError("Unreconciled write token count")

    def measure(script):
        if script is None:
            return {"lines": 0, "seconds": None, "words": None}
        speech = spoken_text(script)
        return {"lines": len(sourced(script)), "seconds": round(estimate_seconds(speech, profile.voice.rate), 3),
                "words": len(speech.split())}

    return {**meta, "task": task["name"], "evidence_sha256": fingerprint(task), "W": measure(w), "V": measure(v),
            "write_s": phases["write"], "verify_s": phases["verify"], "total_s": row["seconds"],
            "judge_tokens": None, "outcome": row.get("error") or "released",
            "edits": match_lines(w, v) if v else None, "draft": w, "final": v,
            "initial_flags": verified["checks"][0]["problems"] if verified else None}


def archive_stats(root):
    results = {}
    # Later user runs do not belong to this historical sample.
    for name in LIVE_RUNS:
        folder = root / "runs/agent" / name
        log = events(folder)
        times, calls, errors = Counter(), Counter(), Counter()
        for e in log:
            if e["event"] == "phase_end":
                times[e["phase"]] += e["seconds"]
            elif e["event"] == "tool_result":
                calls[e["name"]] += 1
                if not e["ok"]:
                    errors[e["name"]] += 1
        models = [e for e in log if e["event"] == "model_turn"]
        structured = [e for e in log if e["event"] == "structured_output"]
        results[folder.name] = {
            "phase_seconds": {k: round(v, 1) for k, v in times.items()}, "phase_total": round(sum(times.values()), 1),
            "wall_span": (datetime.fromisoformat(log[-1]["ts"]) - datetime.fromisoformat(log[0]["ts"])).total_seconds(),
            "first": log[0]["ts"], "last": log[-1]["ts"], "loop_turns": len(models),
            "loop_tokens": sum(e["prompt_tokens"] + e["completion_tokens"] for e in models),
            "structured_turns": len(structured),
            "structured_tokens": sum(e["prompt_tokens"] + e["completion_tokens"] for e in structured),
            "tools": dict(calls), "failed_tools": dict(errors)}
    return results


def historic_models(folder):
    by_model = {}
    for r in read(folder / "report.json")["rows"]:
        x = {k: r.get(k) for k in ["task", "model", "completed", "seconds", "lines", "tokens", "write_steps",
                                    "invalid_tool_calls", "static_supported", "judged_supported"]}
        if x["model"].startswith("qwen"):
            log = events(folder / slug(x["model"]) / x["task"])
            calls = [e for e in log if e["event"] == "structured_output"]
            x["write_steps"] = len(calls)
            x["invalid_tool_calls"] = sum(not e["ok"] for e in calls)
            x["tokens"] = sum(e["prompt_tokens"] + e["completion_tokens"] for e in calls)
        by_model.setdefault(x["model"], []).append(x)
    averages = {}
    for name, rows in by_model.items():
        avg = {"completed": sum(r["completed"] for r in rows), "attempted": len(rows)}
        for key in ["write_steps", "invalid_tool_calls", "tokens", "seconds", "static_supported", "judged_supported"]:
            vals = [x[key] for x in rows if x[key] is not None]
            avg[key] = round(mean(vals), 5) if vals else None
        averages[name] = avg
    return {"rows": by_model, "averages": averages}


def audit(root=ROOT):
    base = root / "runs/eval"
    tasks = {t["name"]: t for t in load_tasks(root / "data/eval_tasks")}
    profile = load_profile()
    pairs = []
    for row in read(base / PRIMARY / "report.json")["rows"]:
        if row["model"] == "qwen3:4b-instruct":
            folder = base / PRIMARY / slug(row["model"]) / row["task"]
            pairs.append(comparison(folder, tasks[row["task"]], row, profile))
    return {"primary": historic_models(base / PRIMARY), "pilot": historic_models(base / PILOT),
            "paired": pairs, "live": archive_stats(root)}


if __name__ == "__main__":
    data = audit()
    dump(ROOT / "evidence/historical.json", data)
    print({k: v["averages"] for k, v in data.items() if k in {"pilot", "primary"}})
    for pair in data["paired"]:
        print({k: v for k, v in pair.items() if k not in {"draft", "final", "initial_flags"}})
    print(data["live"])
