"""How sensitive are the retention counts to requiring evidence on the same line?

Cues are imperfect. A fully supported *line* with the expected ID and terms is
a stricter proxy. No human ratings or adjudication are imputed here.
"""
import argparse
import csv
from collections import Counter
from pathlib import Path

from research.corpus import ROOT, require
from research.experiment import read, dump
from research.results import paired_interval

LEVELS = ("spoken", "cited", "audit", "llama", "both")
GROUPS = ("historical", "original", "archive", "stress")


def qualified(scope, labels):
    result = {"spoken": set(scope["spoken"]), "cited": set(scope["cited"]),
              "audit": set(), "llama": set(), "both": set()}
    for key, parts in scope["cited"].items():
        for part in parts:
            desk, llama = labels[part]
            if desk == "F":
                result["audit"].add(key)
            if llama == "F":
                result["llama"].add(key)
            if desk == llama == "F":
                result["both"].add(key)
    require(result["both"] <= result["llama"] <= result["cited"] <= result["spoken"], "Inconsistent cues")
    require(result["both"] <= result["audit"] <= result["cited"], "Inconsistent ratings")
    return result


def report(folder):
    with (folder / "ai_audit.csv").open(encoding="utf-8-sig", newline="") as f:
        lookup = {r["item_sha256"]: r["AI_label"] for r in csv.DictReader(f)}
    cases = read(folder / "pairs.json")
    groups, rows = {}, []
    for name in GROUPS:
        group = [r for r in cases if r["group"] == name]
        paired = [r for r in group if r["edits"] is not None]
        for row in group:
            for arm in ("W", "V"):
                labels = {line["part"]: (lookup[line["id"]], line["label"]) for line in row[arm]["per_line"]}
                row[arm]["filtered"] = qualified(row["retention"][arm], labels)
        result = {}
        for level in LEVELS:
            summary = {}
            for mode, items in (("paired", paired), ("all", group)):
                counts = Counter()
                for row in items:
                    w, v = [row[arm]["filtered"][level] for arm in ("W", "V")]
                    counts.update(W=len(w), V=len(v), retained=len(w & v), lost=len(w - v), added=len(v - w))
                    if mode == "all":
                        rows.append([name, row["name"], row["anchors"], level, int(row["edits"] is not None),
                                     *[" ".join(sorted(k)) for k in (w, v, w & v, w - v, v - w)]])
                summary[mode] = {"n": len(items), **counts, "available": 4 * len(items),
                                 "retention": counts["retained"] / counts["W"] if counts["W"] else None,
                                 "delta_per_task": paired_interval(items, lambda row:
                                    len(row["V"]["filtered"][level]) - len(row["W"]["filtered"][level]))}
            result[level] = summary
        groups[name] = result
    dump(folder / "qualified_retention.json", {"groups": groups,
         "note": "A cue counts once per script. Cited requires the expected PID. Audit, Llama and both also "
                 "require a full-support label on the same line. All are proxies using post-hoc lexical cues."})
    with (folder / "qualified_retention.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["group", "trial", "anchor_set", "rule", "paired", "W", "V", "retained", "lost", "added"])
        writer.writerows(rows)
    return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "evidence/results")
    for group, data in report(parser.parse_args().folder).items():
        print(group, [(k, c["paired"]["retained"], c["paired"]["W"], c["paired"]["V"]) for k, c in data.items()])
