"""AI-assisted, post-hoc evidence audit of the recorded W/V units.

These are fixed, inspectable analyst notes, not human ratings, a test oracle or
blinded output. A different generation requires a fresh audit. Never impute missing labels.
"""
import argparse
from collections import Counter
import csv
from pathlib import Path

from research.design import ROOT, cases
from research.experiment import dump
from research.historical import audit
from research.results import paired_interval
from research.score import material, load_trials
from research.review import LABELS


def load_notes(pool):
    lookup = {k[:10]: k for k in pool}
    if len(lookup) != len(pool):
        raise ValueError("Prefix collision")
    annotations = {}
    with Path(__file__).with_name("audit_notes.tsv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            for prefix in row["units"].split():
                key = lookup.get(prefix)
                if not key or key in annotations or row["label"] not in LABELS or not row["basis"].strip():
                    raise ValueError("Unexpected annotation " + prefix)
                annotations[key] = {"label": row["label"], "basis": row["basis"]}
    if set(annotations) != set(pool):
        raise ValueError("The saved labels apply only to the recorded outputs")
    return annotations


def summarize(rows):
    def arm(group, side):
        labels = Counter(v for r in group for v in r[side])
        return {"counts": dict(labels), "lines": sum(labels.values()),
                "rate": labels["F"]/sum(labels.values()) if labels else None,
                "F_per_attempt": labels["F"]/len(group) if group else None}
    out = {}
    for name in ("historical", "original", "archive", "stress"):
        subset = [r for r in rows if r["group"] == name]
        both = [r for r in subset if r["both"]]
        out[name] = {"all": {side:arm(subset, side) for side in ["W","V"]},
                     "both": {side:arm(both, side) for side in ["W","V"]},
                     "paired_rate": paired_interval(both, lambda x: (
                         x["V"].count("F")/len(x["V"]) - x["W"].count("F")/len(x["W"]))
                         if x["V"] and x["W"] else None),
                     "F_gain": paired_interval(subset, lambda x:x["V"].count("F")-x["W"].count("F"))}
    return out


def report(folder, out):
    trials = load_trials(folder)
    old = audit()["paired"]
    tasks = {t["name"]: t for ts in cases().values() for t in ts}
    pool, index = material(trials, old, [], tasks)
    notes = load_notes(pool)
    task_rows, detail = [], []
    for i, t in enumerate(old + trials):
        historical = i < len(old)
        name = f"old-T{i + 1}" if historical else t["name"]
        group = "historical" if historical else t["group"]
        both = bool(t["final"]) if historical else t["V"]["completed"]
        row = {"name":name, "task":t["task"], "group":group, "both":both}
        for arm in ("W","V"):
            hits = [(k, v) for k,v in index.items() if k.startswith(f"{name}/{arm}/")]
            row[arm] = [notes[meta["id"]]["label"] for _,meta in hits]
            for k, meta in hits:
                key = meta["id"]
                item = pool[key][0]
                detail.append([k, group, key, ",".join(meta["pids"]), item["câu"], notes[key]["label"],
                               notes[key]["basis"]])
        task_rows.append(row)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "ai_audit.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["occurrence","group","item_sha256","passages","statement","AI_label","AI_rationale"])
        writer.writerows(detail)
    data = {"note":"Unblinded retrospective AI audit, never substitute for raters A or B.",
            "unique":len(pool),"occurrences":len(index),"summary":summarize(task_rows),"rows":task_rows}
    dump(out / "ai_audit.json", data)
    print(data["unique"],data["occurrences"])
    return data


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--trials", type=Path, default=ROOT/"runs/defense")
    p.add_argument("--out", type=Path, default=ROOT/"evidence/results")
    args = p.parse_args()
    report(args.trials, args.out)
