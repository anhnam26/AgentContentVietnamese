"""Paired offline ablation. The two policies share one generated draft per task."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import time

from agentcontent.evaluation import OfflineWeb, WRITE_ONLY, prepare, slug
from agentcontent.harness import Workspace
from agentcontent.llm import ModelError, create_model
from agentcontent.session import open_session
from agentcontent.tools.verify import JUDGE_SCHEMA, estimate_seconds, script_lines, spoken_text
from agentcontent.workflow import Workflow


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


class Meter:
    """Record actual usage including retries and in-loop judging. Exclude post-hoc scoring."""

    def __init__(self, model):
        self.model = model
        self.name = model.name
        self.stage = "write"
        self.calls = []

    def chat(self, messages, **options):
        stage = "judge" if options.get("schema") == JUDGE_SCHEMA else self.stage
        start = time.monotonic()
        try:
            turn = self.model.chat(messages, **options)
        except ModelError:
            self.calls.append({"stage": stage, "seconds": round(time.monotonic() - start, 4),
                               "ok": False, "prompt": None, "completion": None})
            raise
        self.calls.append({"stage": stage, "seconds": round(time.monotonic() - start, 4), "ok": True,
                           "prompt": turn.prompt_tokens, "completion": turn.completion_tokens})
        return turn


def sourced(script):
    return [line for line in script_lines(script) if line["sources"]] if script else []


def match_lines(before, after):
    """Exact matches with multiplicity; edits are not inferred from lexical similarity."""
    remaining = sourced(after)
    removed, kept = [], []
    for old in sourced(before):
        match = next((i for i, new in enumerate(remaining)
                      if old["text"] == new["text"] and old["sources"] == new["sources"]), None)
        if match is None:
            removed.append(old["part"])
        else:
            kept.append([old["part"], remaining.pop(match)["part"]])
    return {"identical": kept, "unmatched_before": removed,
            "unmatched_after": [line["part"] for line in remaining]}


def _record(label, task, draft_id, result, script, calls, seconds, path, profile, invalid):
    # A failed model request need not report token counts. Do not impute them as zero.
    complete = all(c["ok"] and c["prompt"] is not None and c["completion"] is not None for c in calls)
    tokens = sum(c["prompt"] + c["completion"] for c in calls) if complete else None
    row = {"model": label, "task": task["name"], "evidence_sha256": fingerprint(task),
           "draft_sha256": draft_id, "completed": result["status"] == "ok",
           "error": result.get("error", ""), "seconds": round(seconds, 4),
           "write_steps": sum(c["stage"] != "judge" for c in calls), "tool_calls": 0,
           "invalid_tool_calls": invalid, "tokens": tokens, "calls": list(calls),
           "workspace": str(path), "output_lines": len(sourced(script))}
    if script:
        row["final_script"] = script
        row["estimated_seconds"] = round(estimate_seconds(spoken_text(script), profile.voice.rate), 3)
    return row


def _execute(workflow, phase):
    start = time.monotonic()
    try:
        result = workflow.run(until=phase)[0]
    except ModelError as error:
        result = {"status": "failed", "error": str(error)}
    return result, time.monotonic() - start


def run_paired(model_name, tasks, config, profile, out_root, log=print, model=None):
    """Run both arms with one frozen draft. No live research, TTS, or publication."""
    if model is None:
        model = create_model(replace(config.model, name=model_name))
        model.ensure_ready()
    root = Path(out_root).resolve() / slug(model_name)
    cfg = replace(config, model=replace(config.model, name=model_name),
                  paths=replace(config.paths, runs=str(root)))
    rows = []
    try:
        for task in tasks:
            name = task["name"]
            if not name or name in {".", ".."} or Path(name).name != name or "/" in name or "\\" in name:
                raise ValueError("Mã task không hợp lệ")
            if (root / name).exists():
                raise FileExistsError(f"Không dùng lại kết quả cũ của {name}")
            workspace = prepare(task, root)
            topic = Workspace(workspace.dir, "topic-1")
            meter = Meter(model)
            session = open_session(name, interactive=False, verbose=False, model=meter, config=cfg,
                                   profile=profile, services={"web": OfflineWeb()})
            pipeline = Workflow(session)
            first, write_time = _execute(pipeline, "write")
            raw = topic.read_json("script.json", {})
            draft = {k: v for k, v in raw.items() if k != "stats"} or None
            draft_id = fingerprint(draft) if draft else None
            first_errors = raw.get("stats", {}).get("invalid_tool_calls", len(meter.calls))
            before = _record(model_name + WRITE_ONLY, task, draft_id, first, draft, meter.calls,
                             write_time, workspace.dir, profile, first_errors)
            last, extra = first, 0.0
            if draft and before["completed"]:
                meter.stage = "rewrite"
                last, extra = _execute(pipeline, "verify")
            verified = topic.read_json("verified.json", {})
            final = verified.get("script") if last["status"] == "ok" else None
            events = [json.loads(line) for line in workspace.path("transcript.jsonl").read_text(
                encoding="utf-8").splitlines()]
            invalid = sum(e["event"] == "structured_output" and not e["ok"] for e in events)
            after = _record(model_name, task, draft_id, last, final, meter.calls, write_time + extra,
                            workspace.dir, profile, invalid)
            after["verify_seconds"] = round(extra, 4)
            after["edits"] = match_lines(draft, final) if final else None
            checks = verified.get("checks") or topic.read_json("verify_attempts.json", [])
            if checks:
                after["verify_rounds"] = len(checks)
                after["draft_problems"] = len({p["part"] for p in checks[0]["problems"] if p["part"] != "judge"})
                after["judge_errors"] = sum(p["part"] == "judge" for c in checks for p in c["problems"])
            workspace.write_json("comparison.json", [before, after])
            rows.extend((before, after))
            log(f"  {model_name} · {name} · Write {first['status']} · Verify {last['status']}")
    finally:
        if hasattr(model, "unload"):
            model.unload()
    return rows
