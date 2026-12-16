"""Freeze the evidence BEFORE generation. No live network or changing trends."""
from pathlib import Path
import re
import sqlite3

from agentcontent.evaluation import load_tasks
from agentcontent.paired import fingerprint
from agentcontent.text import chunk, sentences

ROOT = Path(__file__).resolve().parents[1]
SEEDS = (20261216, 20261217, 20261218)
# Two hand-selected, nonsensitive reports per archive category. The selection is purposive.
ARCHIVE_ROWS = (20833, 26747, 26764, 16583, 19027, 28574, 19747, 9541, 5109, 9361,
                27657, 17917, 8832, 15241, 31164, 23785, 40115, 12399, 7532, 4955)
FROZEN_NOW = "Thứ Tư, 16/12/2026 18:00"
NUMBER = re.compile(r"(?<![\w.,/])(?:[1-9]\d{1,4})(?![\w/]|[.,]\d)")


def archive_tasks(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        for idx, rid in enumerate(ARCHIVE_ROWS, 1):
            doc, source, cat, title, body = db.execute(
                "SELECT doc_id,source,category,title,body FROM articles WHERE rowid=?", (rid,)).fetchone()
            passages = [{"id": f"S1-P{i}", "text": text} for i, text in enumerate(chunk(body.splitlines()), 1)]
            candidates = [(p["id"], sentence) for p in passages for sentence in sentences(p["text"])
                          if 15 <= len(sentence.split()) <= 43 and "<" not in sentence
                          and re.search("[a-zA-ZÀ-ỹ]", sentence)]
            if len(candidates) < 7:
                raise ValueError(f"Source changed: {rid}")
            # Extractive notes, in order. No Qwen generation, no inference about the publication date.
            notes = [{"id": f"N{i}", "passage_ids": [pid], "claim": text, "kind": "fact"}
                     for i, (pid, text) in enumerate(candidates[:7], 1)]
            task = {"name": f"archive-{idx:02}", "archive_row": rid, "category": cat,
                    "topic": {"query": title, "angle": "Tóm tắt bài lưu trữ, không xem là tin mới hôm nay."},
                    "research": {"summary": title, "key_points": []},
                    "sources": [{"id": "S1", "title": title, "url": f"archive:{doc[:16]}", "domain": source,
                                 "origin": "archive:" + source, "published": None, "passages": passages}],
                    "notes": notes}
            yield task
    finally:
        db.close()


def corrupt(task):
    """Stress test only. Replace ONE numeral in one note; all evidence stays unchanged."""
    from copy import deepcopy
    evidence = " ".join(p["text"] for p in task["sources"][0]["passages"])
    for i, note in enumerate(task["notes"]):
        for match in NUMBER.finditer(note["claim"]):
            old = match.group()
            # Preserve digit count; exclude modern four-digit years. Dates and product names are eligible.
            if 1900 <= int(old) <= 2100:
                continue
            for digit in "8765432190":
                new = old[:-1] + digit
                if new in evidence or new in task["topic"]["query"] or new == old:
                    continue
                broken = deepcopy(task)
                broken["name"] = task["name"].replace("archive", "stress")
                claim = note["claim"]
                broken["notes"][i]["claim"] = claim[:match.start()] + new + claim[match.end():]
                broken["intervention"] = {"note": note["id"], "from": old, "to": new,
                                          "passage": note["passage_ids"][0]}
                return broken
    return None


def cases(root=ROOT):
    locked = load_tasks(root / "data/eval_tasks")
    if len(locked) != 4:
        raise ValueError("Expected the four archived tasks")
    archive = list(archive_tasks(root / "data/archive.sqlite"))
    stress = [modified for task in archive if (modified := corrupt(task))]
    return {"original": locked, "archive": archive, "stress": stress}


def design(root=ROOT):
    return {group: [{"task": task["name"], "category": task.get("category"), "row": task.get("archive_row"),
                     "sha256": fingerprint(task), "intervention": task.get("intervention"),
                     "seeds": list(SEEDS if group == "original" else SEEDS[:1])}
                    for task in tasks] for group, tasks in cases(root).items()}
