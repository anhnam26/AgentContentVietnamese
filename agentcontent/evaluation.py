"""Offline evaluation: the same frozen evidence, several open models through the same harness, plus the
group's 110M model as a baseline.

A task is a snapshot of one researched topic (topic, research summary, sources with passages, notes),
taken from a finished run with `eval --snapshot <run_id>`. Each model then runs the Write and Verify
phases on that evidence without network access, so every model sees identical input.

Metrics per model:
- completed: the agent finished its phases with status "ok" (Write + Verify gates, or only the Write gate
  for the "write only" ablation). The 110M model has no phase gates, so for it "completed" only means
  "produced at least one sentence"; use `gate_passed` and `supported_per_task` to compare all models;
- gate_passed: the final script exists and every sourced line passes both the deterministic checks and the
  judge, i.e. the same acceptance rule applied to every model's output after the fact;
- supported_per_task: judge-confirmed sourced lines per task, counting a task with no script as 0;
- harness use: in paired mode W counts all Write attempts. V adds all in-loop judge
  and rewrite calls. The separate scoring pass is excluded. The legacy runner only
  counts Write/Rewrite tokens;
- draft problems: lines flagged at the first verification (deterministic checks + self-check);
- kept: share of script lines that survived verification;
- supported: share of final sourced lines that pass the deterministic checks, and share confirmed by
  one fixed judge model (the same judge for every model, run after all models have finished).
  A non-empty quote must occur in the visible excerpt. Empty quotes remain possible;
- quote_found: share of the judge's non-empty quotes that occur in the cited source.
The 110M model cannot call tools, so it continues a news-style prompt built from the same notes; each
of its sentences is cited to its best-matching passage and scored with the same checks.
"""

from dataclasses import replace
import json
from pathlib import Path
import re
import time

from agentcontent.harness import Workspace
from agentcontent.sources import SourceStore
from agentcontent.text import rank, sentences
from agentcontent.web import WebError

TASK_FILES = ("topic.json", "research.json", "sources.json", "notes.json")


class OfflineWeb:
    """Network stand-in for evaluation: pages already in the snapshot are served by the source store."""

    def article(self, url):
        raise WebError("Đang đánh giá offline: chỉ đọc được các nguồn đã có trong ghi chú")

    def get(self, *args, **kwargs):
        raise WebError("Đang đánh giá offline")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "model"


# -- tasks -----------------------------------------------------------------------------------------
def snapshot(run_dir, out_dir):
    """Copy the researched topics of a run into task files. Returns the written paths."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for topic_dir in sorted(run_dir.glob("topic-*")):
        if not all((topic_dir / name).exists() for name in TASK_FILES):
            continue
        task = {name.removesuffix(".json"): json.loads((topic_dir / name).read_text(encoding="utf-8"))
                for name in TASK_FILES}
        task["name"] = f"{run_dir.name}-{topic_dir.name}"
        path = out_dir / f"{task['name']}.json"
        path.write_text(json.dumps(task, ensure_ascii=False, indent=1), encoding="utf-8")
        written.append(path)
    return written


def load_tasks(task_dir):
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(Path(task_dir).glob("*.json"))]


def prepare(task, root):
    """Lay out a run folder in which Discover and Research are already done."""
    workspace = Workspace(root, task["name"])
    workspace.write_json("topics.json", {"topics": [task["topic"]]})
    topic = Workspace(workspace.dir, "topic-1")
    for name in TASK_FILES:
        topic.write_json(name, task[name.removesuffix(".json")])
    return workspace


# -- scoring ---------------------------------------------------------------------------------------
def store_for(task):
    store = SourceStore()
    store.sources = {item["id"]: item for item in task["sources"]}
    return store


def score(script, store, judge_model=None):
    """Deterministic and judged support of the sourced lines of a script."""
    from agentcontent.tools.verify import judge, script_lines, static_check
    lines = [line for line in script_lines(script) if line["sources"]]
    if not lines:
        return {"lines": 0, "static_supported": 0.0, "judged_supported": None, "supported_lines": 0,
                "all_supported": False}
    sourced = {line["part"] for line in lines}
    static_problems = {p["part"] for p in static_check(store, script)}
    static_bad = static_problems & sourced
    result = {"lines": len(lines), "static_supported": round(1 - len(static_bad) / len(lines), 3),
              "judged_supported": None, "supported_lines": None, "all_supported": None}
    if judge_model is not None:
        trace = []
        problems = judge(judge_model, store, script, trace=trace)
        result["verdicts"] = trace
        result["missing_verdicts"] = len(lines) - len(trace)
        if len(trace) == len(lines) and not any(p["part"] == "judge" for p in problems):
            judged_bad = {p["part"] for p in problems} & sourced
            quotes = [v["quote_found"] for v in trace if v["quote_found"] is not None]
            result.update({
                "judged_supported": round(1 - len(judged_bad) / len(lines), 3),
                "supported_lines": len(lines) - len(judged_bad),
                "all_supported": not judged_bad and not static_problems,
                "quote_found": round(sum(quotes) / len(quotes), 3) if quotes else None})
    return result


def cite_sentences(text, store, min_words=5):
    """Turn free text into a script whose lines cite their best-matching passage (for the baseline)."""
    passages = [p for source in store.sources.values() for p in source["passages"]]
    lines = []
    for sentence in sentences(text):
        if len(sentence.split()) < min_words:
            continue
        best = rank([p["text"] for p in passages], sentence, limit=1)
        lines.append({"text": sentence, "sources": [passages[best[0]]["id"]] if best else []})
    if not lines:
        return None
    return {"title": "baseline", "hook": lines[0], "body": lines[1:], "cta": "", "caption": "", "hashtags": []}


# -- runners ---------------------------------------------------------------------------------------
def write_stats_from_transcript(run_dir):
    """Write-phase stats rebuilt from transcript.jsonl, for a task that failed before script.json was saved."""
    stats = {"steps": 0, "tool_calls": 0, "invalid_tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    path = Path(run_dir) / "transcript.jsonl"
    if not path.exists():
        return stats
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") != "structured_output" or event.get("phase") != "write":
            continue
        stats["steps"] += 1
        stats["invalid_tool_calls"] += 0 if event.get("ok") else 1
        stats["prompt_tokens"] += event.get("prompt_tokens") or 0
        stats["completion_tokens"] += event.get("completion_tokens") or 0
    return stats


WRITE_ONLY = " · chỉ Write"  # label suffix of the ablation without Verify/Rewrite


def run_model(model_name, tasks, config, profile, out_root, log=print, model=None, verify=True):
    """Run Write + Verify for every task with one Ollama/OpenAI-compatible model. With verify=False the
    run stops after Write and the draft itself is scored (ablation: no Verify/Rewrite loop)."""
    from agentcontent.llm import ModelError, create_model
    from agentcontent.session import open_session
    from agentcontent.workflow import Workflow
    if model is None:
        model = create_model(replace(config.model, name=model_name))
        model.ensure_ready()
    label = model_name if verify else model_name + WRITE_ONLY
    model_config = replace(config, model=replace(config.model, name=model_name),
                           paths=replace(config.paths, runs=str(Path(out_root) / slug(label))))
    rows = []
    for task in tasks:
        workspace = prepare(task, model_config.paths.resolve("runs"))
        session = open_session(task["name"], interactive=False, verbose=False, model=model, config=model_config,
                               profile=profile, services={"web": OfflineWeb()})
        started = time.monotonic()
        try:
            result = Workflow(session).run(until="verify" if verify else "write")[0]
        except ModelError as exc:
            result = {"status": "failed", "error": str(exc)}
        topic = Workspace(workspace.dir, "topic-1")
        write = (topic.read_json("script.json", {}) or {}).get("stats") or write_stats_from_transcript(workspace.dir)
        verified = topic.read_json("verified.json")
        row = {"model": label, "task": task["name"], "completed": result["status"] == "ok",
               "error": result.get("error", ""), "seconds": round(time.monotonic() - started, 1),
               "write_steps": write.get("steps", 0), "tool_calls": write.get("tool_calls", 0),
               "invalid_tool_calls": write.get("invalid_tool_calls", 0),
               "tokens": write.get("prompt_tokens", 0) + write.get("completion_tokens", 0),
               "workspace": str(workspace.dir)}
        if verified:
            checks = verified.get("checks") or [{"problems": []}]
            row.update({"draft_problems": len(checks[0]["problems"]), "verify_rounds": len(checks),
                        "estimated_seconds": verified.get("estimated_seconds"), "final_script": verified["script"]})
        elif not verify and result["status"] == "ok":
            draft = topic.read_json("script.json", {}) or {}
            row["final_script"] = {k: v for k, v in draft.items() if k != "stats"}
        log(f"  {label} · {task['name']}: {'xong' if row['completed'] else 'lỗi ' + row['error'][:80]} "
            f"({row['seconds']}s)")
        rows.append(row)
    if hasattr(model, "unload"):
        model.unload()
    return rows


def run_baseline(directory, tasks, log=print):
    from agentcontent.baseline import BaselineModel, news_prompt
    model = BaselineModel(directory)
    rows = []
    for task in tasks:
        output = model.complete(news_prompt(task["topic"], task["notes"]))
        script = cite_sentences(output["text"], store_for(task))
        rows.append({"model": model.name, "task": task["name"], "completed": script is not None, "error": "",
                     "seconds": output["seconds"], "write_steps": 1, "tool_calls": 0, "invalid_tool_calls": 0,
                     "tokens": output["tokens"], "generated": output["text"], "final_script": script})
        log(f"  {model.name} · {task['name']}: {len(sentences(output['text']))} câu ({output['seconds']}s)")
    del model
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:  # freeing GPU memory is best effort
        pass
    return rows


def add_scores(rows, tasks, judge_model, log=print):
    by_name = {task["name"]: task for task in tasks}
    for row in rows:
        if row.get("final_script"):
            row.update(score(row["final_script"], store_for(by_name[row["task"]]), judge_model))
    log(f"  Đã chấm {sum(1 for r in rows if 'lines' in r)} kịch bản bằng {getattr(judge_model, 'name', '?')}")
    return rows


def summarize(rows):
    summary = []
    for name in dict.fromkeys(row["model"] for row in rows):
        group = [row for row in rows if row["model"] == name]
        scored = [row for row in group if row.get("lines")]

        def mean(key, items=group):
            values = [row[key] for row in items if row.get(key) is not None]
            return round(sum(values) / len(values), 3) if values else None
        # No script contributes zero output. A missing verdict is not a negative verdict.
        complete = all(row.get("supported_lines") is not None for row in scored)
        summary.append({
            "model": name, "tasks": len(group), "completed": sum(row["completed"] for row in group),
            # Write is one schema-constrained call per attempt: an attempt that fails schema or validator
            # counts as an invalid output (the same counter the agent loop uses for bad tool calls).
            "write_steps": mean("write_steps"), "invalid_outputs": mean("invalid_tool_calls"),
            "tokens": mean("tokens"), "seconds": mean("seconds"), "draft_problems": mean("draft_problems"),
            "lines": mean("lines", scored), "static_supported": mean("static_supported", scored),
            "judged_supported": mean("judged_supported", scored), "quote_found": mean("quote_found", scored),
            "unjudged": sum(row.get("supported_lines") is None for row in scored),
            "gate_passed": sum(bool(row.get("all_supported")) for row in group) if complete else None,
            "supported_per_task": (round(sum(row["supported_lines"] for row in scored) / len(group), 3)
                                   if complete else None)})
    return summary


def markdown(summary, judge_name):
    def fmt(value, percent=False):
        if value is None:
            return "–"
        return f"{value * 100:.0f}%" if percent else f"{value:g}"
    lines = [f"Giám khảo: {judge_name}", "",
             "Tỷ lệ tự động chỉ mô tả các phép kiểm tra đã chạy. Cần đối chiếu độc lập từng câu với nguồn.",
             "Khi so cặp, token và giây gồm cả giám khảo trong Verify, loại lần chấm sau thí nghiệm.", "",
             "| Model | Hoàn thành | Lượt gọi model (Write) | Output không đạt | Token | Giây | Lỗi bản nháp | Câu có nguồn "
             "| Qua kiểm tra tĩnh | Giám khảo đồng ý | Trích dẫn khớp | Qua hai lớp | Câu được máy chấp nhận/task |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in summary:
        lines.append(f"| {row['model']} | {row['completed']}/{row['tasks']} | {fmt(row['write_steps'])} | "
                     f"{fmt(row['invalid_outputs'])} | {fmt(row['tokens'])} | {fmt(row['seconds'])} | "
                     f"{fmt(row['draft_problems'])} | {fmt(row['lines'])} | {fmt(row['static_supported'], True)} | "
                     f"{fmt(row['judged_supported'], True)} | {fmt(row.get('quote_found'), True)} | "
                     f"{fmt(row.get('gate_passed'))}/{row['tasks']} | {fmt(row.get('supported_per_task'))} |")
    return "\n".join(lines)
