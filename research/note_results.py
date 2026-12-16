"""Regenerate the note sensitivity tables. Do not score disappearance as a correction."""
import argparse
from collections import Counter
import csv
from pathlib import Path

from agentcontent.paired import fingerprint, sourced
from agentcontent.tools.verify import script_lines
from research import device, note_control, slots
from research.corpus import ROOT, require
from research.experiment import read, dump
from research.results import drop_only, descriptive
from research.retention import plain
from research.slot_results import classify


def normalized_outcome(script, ref, passage, altered):
    """Preserve material numbers during punctuation normalization. Require the same citations."""
    valid = {plain(ref["text"]), plain(passage)}
    matched = any(plain(row["text"]) in valid and row.get("sources") == ref["sources"] for row in sourced(script))
    faulty = bool(script and altered != ref["text"] and any(
        plain(row["text"]) == plain(altered) for row in script_lines(script)))
    return {"reference_or_passage": matched, "normalized_wrong": faulty,
            "only_normalized_good": matched and not faulty}


def validate_run(root, task, draft, spec):
    name, key = spec["name"], spec["case"]
    trial = read(root / "trials" / (name + ".json"))
    require(trial["case"] == spec and trial["original"] == draft and fingerprint(draft) == spec["draft"],
            "Unexpected draft: " + name)
    ws = root / "work" / name / key / "topic-1"
    for filename in ("sources", "notes", "topic", "research"):
        require(read(ws / (filename + ".json")) == task[filename], "Changed input: " + name)
    require(fingerprint(task) == spec["task"] and read(ws / "verify_round_0.json") == draft, "Input drift")
    checks = trial["checks"]
    require(checks and read(ws / "verify_attempts.json") == checks, "Missing verification rounds")
    require(not any(x["part"] == "judge" for x in checks[0]["problems"]), "First verdict missing")
    require(drop_only(draft, checks, "+5%", 45) == trial["D"], "Different derived policy")
    if trial["V"]:
        output = read(ws / "verified.json")
        require(output["script"] == trial["V"] and output["selected_round"] == trial["selected"] and
                output["unchecked_sourced_lines"] == trial["unchecked"], "V differs")
    else:
        require(trial["error"] and not (ws / "verified.json").exists(), "Unrecorded failure")
    require(len(trial["requests"]) == len(trial["calls"]), "Missing calls")
    for req, call in zip(trial["requests"], trial["calls"], strict=True):
        require((req["prompt_eval_count"], req["eval_count"]) == (call["prompt"], call["completion"]),
                "Model usage mismatch")
    full = all(c["ok"] and c["prompt"] is not None and c["completion"] is not None for c in trial["calls"])
    usage = sum(c["prompt"] + c["completion"] for c in trial["calls"]) if full else None
    require(trial["tokens"] == usage, "Token sum mismatch: " + name)
    return trial


def first_request_hashes(trial):
    hashes = []
    for request in trial["requests"]:
        if request["stage"] != "judge":
            break
        hashes.append(request["request_sha256"])
    return hashes


def summarize(items):
    return {"n": len(items), "exact": dict(Counter(r["outcome"] for r in items)),
            **{key: sum(r[key] for r in items) for key in (
                "untouched", "reference_or_passage", "normalized_wrong", "only_normalized_good",
                "flagged", "same_initial_request", "same_initial_decision", "same_D", "out", "unchecked",
                "rewrite", "judge_errors")},
            "seconds": descriptive(r["seconds"] for r in items), "tokens": descriptive(r["tokens"] for r in items)}


def report(base, followup, out):
    ref_plan, plan = slots.design(), note_control.design()
    require(read(base / "plan.json") == ref_plan and read(followup / "plan.json") == plan, "Plan drift")
    records = {r["key"]: r for r in slots.inputs()}
    rows, baseline = [], {}
    for is_base, spec, root in [(True, s, base) for s in ref_plan["order"]] + [
            (False, s, followup) for s in plan["order"]]:
        key, kind, mode = spec["case"], spec["kind"], spec.get("note", "reference")
        r = records[key]
        task, draft = slots.construct(r, kind) if is_base else note_control.alternate(r, spec)
        trial = validate_run(root, task, draft, spec)
        if is_base:
            baseline[key, kind] = trial
        other = baseline[key, kind]
        require(other["original"] == draft and other["case"]["target"] == spec["target"], "Not paired")
        index = r["target"]
        fixed = slots.construct(r, "value")[1]
        ref = sourced(fixed)[index]
        altered = sourced(draft)[index]["text"]
        outcome = classify(trial["V"], fixed, index, altered)
        norm = normalized_outcome(trial["V"], ref, r["excerpts"][index]["text"], altered)
        def flags(t):
            return sorted(x["part"] for x in t["checks"][0]["problems"])

        rows.append({"case": key, "note": mode, "kind": kind, "target": spec["target"],
                     "same_initial_request": first_request_hashes(trial) == first_request_hashes(other),
                     "same_initial_decision": flags(trial) == flags(other), "same_D": other["D"] == trial["D"],
                     "flagged": spec["target"] in flags(trial), "rewrite": any(
                         c["stage"] == "rewrite" for c in trial["calls"]),
                     "seconds": trial["seconds"], "tokens": trial["tokens"], "error": trial["error"],
                     "unchecked": len(trial["unchecked"] or []), "judge_errors": sum(
                         p["part"] == "judge" for step in trial["checks"] for p in step["problems"]),
                     **outcome, **norm})
    summary = {}
    for mode, kind in [("reference", k) for k in slots.TYPES] + note_control.VARIANTS:
        items = [r for r in rows if r["note"] == mode and r["kind"] == kind]
        require(len(set(r["case"] for r in items)) == len(items) == 24, "Incomplete condition")
        summary[f"{mode}_{kind}"] = summarize(items)
    info = {"protocol": fingerprint(plan), "summary": summary,
            "baseline": "72 existing runs as reference. 120 new runs, 24 documents shared across conditions.",
            "device": device.summary(followup / "device.csv") if (followup / "device.csv").is_file() else None}
    dump(out / "note_control.json", info)
    with (out / "note_control.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: (r["case"], r["kind"], r["note"])))
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=ROOT / "runs/slots")
    parser.add_argument("--followup", type=Path, default=ROOT / "runs/note_control")
    parser.add_argument("--out", type=Path, default=ROOT / "evidence/results")
    args = parser.parse_args()
    print(report(args.base, args.followup, args.out))
