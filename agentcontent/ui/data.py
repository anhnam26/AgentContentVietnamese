"""Read-only views of runs, evaluation reports and system status for the web UI (plain JSON-able dicts)."""

import contextlib
import json
from pathlib import Path
import time

from agentcontent.workflow import PHASES, Workflow

MAX_EVENT_TEXT = 600
SERVED_SUFFIXES = {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".srt": "text/plain; charset=utf-8",
                   ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                   ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _short(text, limit=MAX_EVENT_TEXT):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit - 1] + "…"


# -- runs --------------------------------------------------------------------------------------------
def topic_dirs(run_dir):
    dirs = [d for d in Path(run_dir).glob("topic-*") if d.is_dir() and d.name[6:].isdigit()]
    return sorted(dirs, key=lambda d: int(d.name[6:]))


def topic_progress(topic_dir):
    """Phases whose output file exists, in pipeline order (discover belongs to the run, not the topic)."""
    return [p for p in PHASES[1:] if (topic_dir / Workflow.OUTPUTS[p]).exists()]


def list_runs(runs_root):
    runs = []
    for run_dir in sorted((d for d in Path(runs_root).glob("*") if d.is_dir()), reverse=True):
        if run_dir.name.startswith("chat-"):
            continue
        summary = _read_json(run_dir / "summary.json")
        topics = []
        for topic_dir in topic_dirs(run_dir):
            topic = _read_json(topic_dir / "topic.json", {})
            topics.append({"index": int(topic_dir.name[6:]), "query": topic.get("query", topic_dir.name),
                           "phases": topic_progress(topic_dir), "video": (topic_dir / "video.mp4").exists()})
        if summary is None:
            status = "running" if _recent(run_dir / "transcript.jsonl") else "stopped"
        elif summary and all(item.get("status") == "ok" for item in summary):
            status = "ok"
        else:
            status = "failed" if summary else "empty"
        runs.append({"id": run_dir.name, "status": status, "topics": topics,
                     "errors": [item.get("error") for item in summary or [] if item.get("error")]})
    return runs


def _recent(path, seconds=120):
    try:
        return time.time() - path.stat().st_mtime < seconds
    except OSError:
        return False


def _cited_sources(sources, script, notes):
    used = {pid.split("-", 1)[0] for line in _script_lines(script) for pid in line.get("sources", [])}
    used |= {pid.split("-", 1)[0] for note in notes for pid in note.get("passage_ids", [])}
    result = []
    for source in sources:
        passages = {p["id"]: p["text"] for p in source.get("passages", [])}
        result.append({k: source.get(k) for k in ("id", "url", "title", "domain", "published", "origin")}
                      | {"cited": source["id"] in used, "passages": passages})
    return result


def _script_lines(script):
    if not script:
        return []
    return [{"part": "hook", **script["hook"]}] + [{"part": f"body[{i}]", **line}
                                                   for i, line in enumerate(script.get("body", []))]


def topic_detail(run_dir, index):
    topic_dir = Path(run_dir) / f"topic-{index}"
    if not topic_dir.is_dir():
        return None
    original = _read_json(topic_dir / "draft.json")
    script = original or _read_json(topic_dir / "script.json")
    verified = _read_json(topic_dir / "verified.json")
    final = verified["script"] if verified else None
    notes = _read_json(topic_dir / "notes.json", [])
    history = (verified or {}).get("checks") or _read_json(topic_dir / "verify_attempts.json", [])
    problems = [problem | {"attempt": check["attempt"]} for check in history
                for problem in check.get("problems", [])]
    files = {name: f"/files/{Path(run_dir).name}/{topic_dir.name}/{name}"
             for name in ("video.mp4", "voice.mp3", "subs.srt") if (topic_dir / name).exists()}
    return {
        "index": index, "topic": _read_json(topic_dir / "topic.json", {}), "phases": topic_progress(topic_dir),
        "research": _read_json(topic_dir / "research.json"), "notes": notes,
        "sources": _cited_sources(_read_json(topic_dir / "sources.json", []), final or script, notes),
        "draft": script, "script": final, "lines": _script_lines(final), "problems": problems,
        "draft_lines": _script_lines(original) if original and original.get("hook") else [],
        "unchecked_sourced_lines": (verified or {}).get("unchecked_sourced_lines"),
        "selected_round": (verified or {}).get("selected_round"),
        "judge_incomplete": bool((verified or {}).get("judge_incomplete") or
                                 any(p["part"] == "judge" for p in problems)),
        "estimated_seconds": (verified or {}).get("estimated_seconds"),
        "produce": _read_json(topic_dir / "produce.json"), "publish": _read_json(topic_dir / "publish.json"),
        "files": files,
    }


def run_detail(runs_root, run_id):
    run_dir = Path(runs_root) / run_id
    if not run_dir.is_dir():
        return None
    return {"id": run_id, "topics": _read_json(run_dir / "topics.json", {}).get("topics", []),
            "summary": _read_json(run_dir / "summary.json"),
            "details": [topic_detail(run_dir, int(d.name[6:])) for d in topic_dirs(run_dir)]}


def run_events(runs_root, run_id, after=0, limit=400):
    """Transcript records from line `after` on, trimmed for display; `next` is the line to ask for next."""
    path = Path(runs_root) / run_id / "transcript.jsonl"
    if not path.exists():
        return {"events": [], "next": after}
    lines = path.read_text(encoding="utf-8").splitlines()
    events = []
    for line in lines[after:after + limit]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        events.append(_display_event(record))
    return {"events": events, "next": after + len(lines[after:after + limit])}


def _display_event(record):
    kind = record.get("event")
    shown = {"ts": record.get("ts", ""), "event": kind}
    if kind == "model_turn":
        shown |= {"content": _short(record.get("content") or "", 300),
                  "tool_calls": [{"name": c.get("name"), "arguments": _short(c.get("arguments"), 200)}
                                 for c in record.get("tool_calls", [])],
                  "tokens": record.get("prompt_tokens", 0) + record.get("completion_tokens", 0),
                  "latency": record.get("latency", 0)}
    elif kind == "tool_result":
        shown |= {"name": record.get("name"), "ok": record.get("ok"), "content": _short(record.get("content", ""))}
    elif kind in {"phase_start", "phase_end"}:
        shown |= {k: record.get(k) for k in ("phase", "status", "error", "seconds", "workspace")}
    elif kind == "structured_output":
        shown |= {k: record.get(k) for k in ("phase", "attempt", "ok", "errors")}
    else:
        shown |= {"message": _short(record.get("message") or {k: v for k, v in record.items()
                                                               if k not in {"ts", "event"}})}
    return shown


def resolve_file(runs_root, relative):
    """Path of a servable media file inside the runs folder, or None (no escapes, known types only)."""
    root = Path(runs_root).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.suffix.lower() not in SERVED_SUFFIXES:
        return None
    return target


# -- evaluation ---------------------------------------------------------------------------------------
def eval_reports(eval_root):
    reports = []
    for run_dir in sorted((d for d in Path(eval_root).glob("*") if d.is_dir()), reverse=True):
        data = _read_json(run_dir / "report.json")
        if not data:
            continue
        markdown = (run_dir / "report.md").read_text(encoding="utf-8") if (run_dir / "report.md").exists() else ""
        judge = markdown.splitlines()[0].split(":", 1)[-1].strip() if markdown else ""
        reports.append({"id": run_dir.name, "judge": judge, "summary": data.get("summary", []),
                        "tasks": sorted({row.get("task") for row in data.get("rows", []) if row.get("task")})})
    return reports


# -- status -------------------------------------------------------------------------------------------
def model_status(config, client=None):
    """Is the model server reachable and is the configured model installed? Never raises."""
    info = {"provider": config.model.provider, "name": config.model.name, "reachable": False, "installed": None}
    try:
        import httpx
        client_cm = contextlib.nullcontext(client) if client is not None else httpx.Client(timeout=2, trust_env=False)
        with client_cm as http:
            if config.model.provider == "ollama":
                names = {m["name"] for m in http.get(config.model.base_url + "/api/tags").json().get("models", [])}
                info["reachable"] = True
                info["installed"] = config.model.name in names or f"{config.model.name}:latest" in names
                info["models"] = sorted(names)
            else:
                info["reachable"] = http.get(config.model.base_url.rstrip("/") + "/models").status_code < 500
    except Exception:  # noqa: BLE001 - a status probe must not break the page
        pass
    return info


def tiktok_status(token_path=None, now=time.time):
    from agentcontent import tiktok_auth
    token = tiktok_auth.load_token(token_path or tiktok_auth.TOKEN_FILE)
    if not token:
        return {"connected": False}
    refresh_left = tiktok_auth.expires_at(token, "refresh_expires_in") - now()
    return {"connected": refresh_left > 0, "scope": token.get("scope", ""),
            "days_left": max(0, int(refresh_left // 86400))}


def archive_status(db_path):
    path = Path(db_path)
    if not path.exists():
        return {"available": False}
    return {"available": True, "megabytes": round(path.stat().st_size / 1e6)}
