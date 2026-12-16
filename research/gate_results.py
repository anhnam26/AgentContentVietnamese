"""Verify and tabulate the observed prefix and the full Research trajectory."""
import argparse
from collections import Counter
import csv
from pathlib import Path

from agentcontent.config import load_agent_config
from agentcontent.harness import Workspace
from agentcontent.paired import fingerprint
from agentcontent.sources import SourceStore
from research.corpus import ROOT, require
from research.experiment import dump, read
from research.historical import events
from research.research_gate import plan, measure
from research.results import descriptive


def usage(calls):
    if any(r.get(k) is None for r in calls for k in ("prompt_eval_count", "eval_count")):
        return None
    return sum(r["prompt_eval_count"] + r["eval_count"] for r in calls)


def replay(task, root):
    name = task["name"]
    trial = read(root / "trials" / (name + ".json"))
    trace = root / "work" / name
    w = Workspace(trace, "topic-1")
    require(trial["task"] == task and w.read_json("topic.json") == task["topic"], "Subject mismatch")
    store = SourceStore(w)
    require(all(s["url"] in task["topic"]["seed_urls"] for s in store.sources.values()), "Unexpected outlet")
    notes = w.read_json("notes.json", [])
    require(measure(notes, store) == trial["final"], "Discrepant notes")
    summary = w.read_json("research.json", {})
    require(bool(summary) == trial["released"] and bool(summary.get("auto_summary")) == trial["auto_summary"],
            "Release mismatch")
    if summary:
        require(trial["final"]["pass"], "Insufficient evidence")
    evs = events(trace)
    failures = Counter(e["name"] for e in evs if e["event"] == "tool_result" and not e["ok"])
    require(dict(failures) == trial["failures"], "Rejected tool counts changed")
    calls = trial["requests"]
    proposals = trial["proposals"]
    for x in proposals:
        # save_note is append-only. The prefix is recoverable from its hash and length.
        before = notes[:x["state"]["n"]]
        require(fingerprint(before) == x["note_hash"] and measure(before, store) == x["state"], "Prefix drift")
        require(0 < x["calls"] <= len(calls) and 0 < x["seconds"] <= trial["seconds"], "Cost drift")
    if summary and not trial["auto_summary"]:
        require(proposals and proposals[-1]["state"] == trial["final"], "Unmatched finish")
    p = proposals[0] if proposals else None
    # With no observed finish, the ungated path runs to the same budget without a proposal.
    n = p["calls"] if p else len(calls)
    out = {"key":name, "topic":task["topic"]["query"], "proposals":len(proposals),
           "first_result":bool(p), "first_ok":bool(p and p["state"]["pass"]),
           "released":trial["released"], "fallback":trial["auto_summary"], "error":trial["error"],
           "rejected_tools":dict(failures), "m0":n, "m1":len(calls),
           "t0":p["seconds"] if p else trial["seconds"], "t1":trial["seconds"],
           "tok0":usage(calls[:n]), "tok1":usage(calls)}
    for k in ("n","sources","domains","passages","exact_substrings"):
        out[k+"0"] = p["state"][k] if p else None
        out[k+"1"] = trial["final"][k] if trial["released"] else None
    return out


def results(root, out, explain=False):
    protocol = plan(load_agent_config().paths.resolve("archive_db"), explain)
    require(read(root / "plan.json") == protocol, "Invalid protocol")
    records = sorted((replay(t, root) for t in protocol["order"]), key=lambda r:r["key"])
    cost = {k:descriptive(r[k] for r in records) for k in ("m0","m1","t0","t1","tok0","tok1")}
    keys = ("first_result","first_ok","released","fallback")
    counts = {k: sum(r[k] for r in records) for k in keys}
    counts["recovered"] = sum(r["first_result"] and not r["first_ok"] and r["released"] for r in records)
    counts["no_finish_then_summary"] = sum(not r["first_result"] and r["fallback"] for r in records)
    counts["rejected"] = dict(sum((Counter(r["rejected_tools"]) for r in records),Counter()))
    counts["lost_valid"] = sum(r["first_ok"] and not r["released"] for r in records)
    payload = {"sha256":fingerprint(protocol), "counts":counts, "cost":cost, "records":records}
    out.mkdir(parents=True, exist_ok=True)
    filename = "gate_explained" if explain else "gate"
    dump(out/(filename+".json"),payload)
    with (out/(filename+".csv")).open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.DictWriter(f, list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print(counts, cost)
    return payload


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--trials",type=Path,default=ROOT/"runs/research_gate")
    p.add_argument("--out",type=Path,default=ROOT/"evidence/results")
    p.add_argument("--explain",action="store_true")
    a = p.parse_args()
    results(a.trials,a.out,a.explain)
