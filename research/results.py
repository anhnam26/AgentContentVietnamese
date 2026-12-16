"""Paired estimands. No missing usage or verdict is converted into a zero.

Blocked outputs count as zero delivered lines or anchors, never as deleted lines.
D is a derived drop-only counterfactual sharing the very first verification result.
"""
import argparse
from collections import Counter, defaultdict
import csv
from difflib import SequenceMatcher
from pathlib import Path
import random
import re
from statistics import mean, median

from agentcontent.paired import fingerprint, sourced, match_lines
from agentcontent.tools.verify import estimate_seconds, spoken_text, script_lines
from agentcontent.workflow import Workflow, MIN_VERIFIED_SHARE
from research.challenge import build, KINDS
from research.design import ROOT, cases
from research.experiment import dump, read
from research.historical import audit, events
from research.retention import compare, presence, load_book, plain
from research.score import load_trials, material, echoes


def ratio(num, den):
    return num / den if den else None


def descriptive(values):
    xs = [v for v in values if v is not None]
    if not xs:
        return {"n": 0, "mean": None, "median": None, "sum": None}
    return {"n": len(xs), "mean": mean(xs), "median": median(xs), "sum": sum(xs)}


def edits(w, v, min_similarity=0.45):
    """Align exact text + ordered passage IDs first, then greedily align residual similar units.

    Sourced slots only. Do not pair unrelated additions with omissions just because both occurred.
    The rule is descriptive; a text revision need not improve support.
    """
    if not w or not v:
        return None
    base = match_lines(w, v)
    old, new = [{line["part"]: line for line in sourced(s)} for s in (w, v)]
    candidates = []
    for x in base["unmatched_before"]:
        for y in base["unmatched_after"]:
            a, b = old[x], new[y]
            r = SequenceMatcher(None, plain(a["text"]).split(), plain(b["text"]).split(), autojunk=False).ratio()
            if r >= min_similarity and (set(a["sources"]) & set(b["sources"]) or r >= .70):
                candidates.append((-r, x, y))
    aligned = []
    left, right = base["unmatched_before"][:], base["unmatched_after"][:]
    for neg, x, y in sorted(candidates):
        if x in left and y in right:
            aligned.append({"from": x, "to": y, "similarity": round(-neg, 4),
                            "citation_changed": old[x]["sources"] != new[y]["sources"]})
            left.remove(x)
            right.remove(y)
    return {"identical": base["identical"], "revised": aligned, "removed": left, "added": right}


def drop_only(script, checks, rate, min_seconds):
    if not script:
        return None
    problems = checks[0]["problems"]
    if any(p["part"] == "judge" for p in problems):
        raise ValueError("Unobserved initial judge result")
    base = Workflow._drop_unsupported(script, problems) if problems else script
    if not base or estimate_seconds(spoken_text(base), rate) < min_seconds * MIN_VERIFIED_SHARE:
        return None
    return base


def error_class(arm):
    if arm["completed"]:
        return "delivered"
    message = arm["error"]
    if "Ollama HTTP" in message:
        return "http"
    if "quá ngắn" in message:
        return "floor"
    if "Không còn câu" in message:
        return "no_survivors"
    return "write_or_rewrite"


def plan_trace(trial, folder):
    paths = list((folder / "work").glob(f"{trial['group']}-{trial['seed']}*/qwen3-4b-instruct/{trial['task']}"))
    if len(paths) != 1:
        raise ValueError("Missing or duplicate trace for " + trial['name'])
    ws = paths[0]
    topic = ws / "topic-1"
    records = events(ws)
    attempts = [ev for ev in records if ev["event"] == "structured_output"][:trial["W"]["write_steps"]]
    initial = attempts[0] if attempts else None
    w, v = trial["W"], trial["V"]
    checks = read(topic / "verify_attempts.json") if (topic / "verify_attempts.json").exists() else []
    if w["completed"]:
        raw = read(topic / "draft.json")
        if fingerprint({k: val for k, val in raw.items() if k != "stats"}) != w["draft_sha256"]:
            raise ValueError("Draft mismatch")
        if not checks or read(topic / "verify_round_0.json") != w["final_script"]:
            raise ValueError("No paired first check")
    if v["completed"] and read(topic / "verified.json")["script"] != v["final_script"]:
        raise ValueError("Verified output drift")
    return (checks, {"first_returned": bool(initial), "first_schema": bool(trial["first_response"]),
                     "first_ok": bool(initial and initial["ok"]), "first_errors": initial["errors"] if initial else [],
                     "soft": bool(w["completed"] and raw["stats"]["status"] == "finished_with_issues"),
                     "attempts": len(attempts), "write_outcome": error_class(w), "verify_outcome": error_class(v),
                     "first_seconds": w["calls"][0]["seconds"],
                     "first_tokens": (w["calls"][0]["prompt"] + w["calls"][0]["completion"]
                                      if w["calls"][0]["ok"] else None),
                     "rounds": len(checks), "flagged": [p["part"] for p in checks[0]["problems"]] if checks else [],
                     "judge_errors": v.get("judge_errors", 0)})


def rejection_flags(meta, qwen, llama):
    q = qwen.get(meta["id"], {})
    other = llama.get(meta["id"], {})
    def rejected(value, good):
        return None if value is None else value != good
    static = meta["static"]
    guarded = rejected(q.get("label"), "pass")
    return {"static": static, "raw": rejected(q.get("raw"), True), "guard": guarded,
            "combined": True if static else guarded, "llama": rejected(other.get("label"), "F")}


def challenge_table(rows, index, qwen, llama):
    out = {}
    for name in [*KINDS, "mutations"]:
        selected = [r for r in rows if r["kind"] == name or (name == "mutations" and r["target_reject"])]
        flags = [rejection_flags(index[r["id"]], qwen, llama) for r in selected]
        out[name] = {"n": len(flags)}
        for key in flags[0]:
            observed = [v[key] for v in flags if v[key] is not None]
            out[name][key] = {"flagged": sum(observed), "observed": len(observed)}
            if name != "control":
                same = [(r, f[key]) for r, f in zip(selected, flags) if f[key] is not None and
                        rejection_flags(index[f"C{r['control']:02d}-control"], qwen, llama)[key] is False]
                out[name][key]["paired_hits"] = sum(r for _, r in same)
                out[name][key]["eligible_pairs"] = len(same)
    return out


def arm_quality(script, rate, anchors, by_key, index, qwen, llama):
    lines = sourced(script)
    ids = [by_key[(line["text"], tuple(line["sources"]))] for line in lines]
    metadatas = [index[k] for k in ids]
    labels = [llama.get(m["id"], {}).get("label") for m in metadatas]
    flags = [rejection_flags(m, qwen, llama) for m in metadatas]
    marks = presence(script, anchors)
    seconds = estimate_seconds(spoken_text(script), rate) if script else None
    return {"released": bool(script), "lines": len(lines), "uncited_hooks": int(bool(script and not
            script["hook"].get("sources"))), "spoken_units": len(script_lines(script)) if script else 0,
            "duration": seconds, "in_target": int(seconds is not None and 45 <= seconds <= 90),
            "anchors": {k: sorted(v) for k, v in marks.items()},
            "llama": dict(Counter(label or "?" for label in labels)), "F": labels.count("F"),
            "observed": len(labels) - labels.count(None), "per_line": [
                {"part": line["part"], "id": m["id"], "label": label, **f}
                for line, m, label, f in zip(lines, metadatas, labels, flags)]}


def totals(rows, arm):
    sides = [r[arm] for r in rows]
    data = {"n": len(sides), "out": sum(s["released"] for s in sides),
            "hits": {k: sum(len(s["anchors"][k]) for s in sides) for k in ["spoken", "cited"]},
            "duration": descriptive(s["duration"] for s in sides)}
    for k in ["lines", "uncited_hooks", "F", "observed", "in_target"]:
        data[k] = sum(s[k] for s in sides)
    data["llama"] = dict(sum((Counter(s["llama"]) for s in sides), Counter()))
    data["F_rate"] = ratio(data["F"], data["observed"])
    data["F_per_attempt"] = ratio(data["F"], len(sides)) if data["observed"] == data["lines"] else None
    data["cited_plus_unsourced_den"] = data["lines"] + data["uncited_hooks"]
    for method in ["static", "raw", "guard", "combined"]:
        observed = [line[method] for s in sides for line in s["per_line"] if line[method] is not None]
        data[method] = {"pass": len(observed) - sum(observed), "observed": len(observed)}
    return data


def paired_interval(rows, metric, iterations=10000):
    """Resample source tasks, keeping the three seeds together. Descriptive percentile interval."""
    groups = defaultdict(list)
    for row in rows:
        diff = metric(row)
        if diff is not None:
            groups[row["task"]].append(diff)
    if not groups:
        return None
    units = [mean(groups[k]) for k in sorted(groups)]
    rand = random.Random(64120)
    boot = sorted(sum(rand.choices(units, k=len(units))) / len(units) for _ in range(iterations))
    return {"task_mean_delta": mean(units), "tasks": len(units), "n": sum(map(len, groups.values())),
            "positive_tasks": sum(v > 0 for v in units), "negative_tasks": sum(v < 0 for v in units),
            "percentile_95": [boot[int(iterations * .025)], boot[int(iterations * .975) - 1]] if len(units)>1 else None}


def group_summary(rows, historic=False):
    pairs = [r for r in rows if r["W"]["released"] and r["V"]["released"]]
    arms = ("W", "V") if historic else ("W", "D", "V", "cue")
    out = {"attempts": len(rows), "unique_tasks": len({r["task"] for r in rows}), "pairs": len(pairs),
           "all": {k: totals(rows, k) for k in arms}, "both": {k: totals(pairs, k) for k in ("W", "V")},
           "edits": {k: sum(len(r["edits"][k]) for r in pairs) for k in ["identical","revised","removed","added"]},
           "threshold": {k: sum(r["threshold"][k] for r in pairs) for k in ["0.35", "0.45", "0.60"]}}
    out["retention"] = {mode: {k: sum(len(r["retention"]["changes"][mode][k]) for r in pairs)
                                for k in ["retained", "lost", "added"]} for mode in ["spoken", "cited"]}
    out["retention_all"] = {mode: {k: sum(len(r["retention"]["changes"][mode][k]) for r in rows)
                                    for k in ["retained", "lost", "added"]} for mode in ["spoken", "cited"]}
    out["F_gain"] = paired_interval(rows, lambda r: r["V"]["F"] - r["W"]["F"] if all(
        r[k]["observed"] == r[k]["lines"] for k in ("W", "V")) else None)
    out["anchors_gain"] = paired_interval(rows, lambda r: len(r["V"]["anchors"]["spoken"]) -
                                            len(r["W"]["anchors"]["spoken"]))
    out["rate_gain"] = paired_interval(pairs, lambda r: (
        r["V"]["F"] / r["V"]["observed"] - r["W"]["F"] / r["W"]["observed"])
        if r["W"]["observed"] and r["V"]["observed"] else None)
    out["costs"] = {k: descriptive(r["costs"][k] for r in rows) for k in rows[0]["costs"]}
    out["changes"] = {k: dict(Counter(r[k] for r in rows)) for k in ["V_outcome", "W_outcome"]}
    if not historic:
        out["write"] = {k: sum(r["trace"][k] for r in rows)
                        for k in ["first_returned","first_schema","first_ok","soft","attempts","judge_errors"]}
        out["write"]["first_nested_type"] = sum(any("kiểu object" in err for err in r["trace"]["first_errors"])
                                                      for r in rows)
        out["write"]["cue_pass"] = sum(r["trace"]["cue_checks"] for r in rows)
        out["write"]["cue_errors"] = sum(r["trace"]["cue_error"] for r in rows)
        out["write"]["rewrite_attempted"] = sum(r["costs"]["rewrite_calls"] > 0 for r in rows)
        out["write"]["no_judge"] = sum(r["W"]["released"] and not r["costs"]["judge_calls"] for r in rows)
        out["write"]["initial_flagged"] = sum(len(r["trace"]["flagged"]) for r in rows)
        out["write"]["gate_after_drop"] = sum(r["D"]["released"] for r in rows)
        out["write"]["cue_vs_W"] = dict(Counter(f"{int(r['cue']['released'])}/{int(r['W']['released'])}" for r in rows))
        if rows[0]["group"] == "stress":
            out["planted"] = {k: sum(r["planted"][k] for r in rows) for k in ("cue","W","D","V")}
    return out


def costs(trial, trace, cue):
    w, v = trial["W"], trial["V"]
    d = {"first_s": trace["first_seconds"], "first_tokens": trace["first_tokens"], "W_s": w["seconds"],
         "V_s": v["seconds"], "extra_s": v["verify_seconds"], "W_tokens": w["tokens"], "V_tokens": v["tokens"],
         "extra_tokens": v["tokens"] - w["tokens"] if v["tokens"] is not None and w["tokens"] is not None else None,
         "cue_s": cue["seconds"], "cue_tokens": cue["tokens"]}
    for stage in ["write", "rewrite", "judge"]:
        calls = [c for c in v["calls"] if c["stage"] == stage]
        d[stage + "_calls"] = len(calls)
        d[stage + "_s"] = sum(c["seconds"] for c in calls)
        for k in ["prompt", "completion"]:
            d[stage + "_" + k] = sum(c[k] for c in calls) if all(c[k] is not None for c in calls) else None
    return d


def restore_rows(trials, old, cues, tasks, folder, index, qwen, llama, protocol):
    book, names = load_book()
    rate = protocol["rate"]
    rows = []
    for i, t in enumerate(old + trials):
        is_old = i < len(old)
        name = f"old-T{i + 1}" if is_old else t["name"]
        task = tasks[t["task"]]
        anchor_key = names[t["task"]]
        scripts = {"W": t["draft"], "V": t["final"]} if is_old else {
            k: t[k].get("final_script") for k in ["W", "V"]}
        w, v = scripts["W"], scripts["V"]
        detail = {"name": name, "group": "historical" if is_old else t["group"], "task": t["task"],
                  "anchors": anchor_key, "edits": edits(w, v), "threshold": {f"{n:.2f}": len(edits(w, v, n)["revised"])
                  for n in (.35, .45, .60)} if w and v else {}, "retention": compare(w, v, book[anchor_key])}
        if is_old:
            detail["costs"] = {"W_s": t["write_s"], "extra_s": t["verify_s"], "V_s": t["total_s"],
                               "W_tokens": t["write_tokens"], "rewrite_tokens": t["rewrite_tokens"]}
            detail.update(W_outcome="delivered", V_outcome="delivered" if v else "floor")
        else:
            checks, trace = plan_trace(t, folder)
            cue = cues[name]
            trace.update(cue_checks=cue["passed_checks"], cue_error=bool(cue["error"]))
            detail["trace"] = trace
            detail["costs"] = costs(t, trace, cue)
            detail.update(W_outcome=trace["write_outcome"], V_outcome=trace["verify_outcome"])
            scripts["D"] = drop_only(w, checks, rate, protocol["min_seconds"])
            scripts["cue"] = cue["first_response"]
            if t["group"] == "stress":
                changed = task["intervention"]["to"]
                pattern = re.compile(r"(?<!\d)" + re.escape(changed) + r"(?!\d)")
                detail["planted"] = {k: bool(s and pattern.search(spoken_text(s))) for k, s in scripts.items()}
                detail["intervention"] = task["intervention"]
        for label, script in scripts.items():
            source = "W" if label == "D" else label
            ids = {(line["text"], tuple(line["sources"])): f"{name}/{source}/{line['part']}"
                   for line in sourced(scripts[source])}
            detail[label] = arm_quality(script, rate, book[anchor_key], ids, index, qwen, llama)
        rows.append(detail)
    return rows


def export_table(rows, path):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w = csv.writer(f)
        w.writerow(["name","group","task","arm","output","lines","uncited_hooks","F","P","U","C","unknown",
                    "duration_s","spoken_anchors","cited_anchors","seconds","tokens","planted_number"])
        for r in rows:
            for k in ["cue", "W", "D", "V"]:
                if k not in r:
                    continue
                a = r[k]
                w.writerow([r["name"],r["group"],r["task"],k,int(a["released"]),a["lines"],a["uncited_hooks"],
                            *[a["llama"].get(label,0) for label in ["F","P","U","C","?"]],
                            round(a["duration"],3) if a["duration"] is not None else "",
                            " ".join(a["anchors"]["spoken"])," ".join(a["anchors"]["cited"]),
                            r["costs"].get(k+"_s"),r["costs"].get(k+"_tokens"),r.get("planted",{}).get(k)])


def analyse(folder, cue_dir, ratings, out, echo_dir=ROOT / "runs/echo"):
    trials = load_trials(folder)
    tasks = {t["name"]:t for ts in cases().values() for t in ts}
    old = audit()["paired"]
    cues = {t["name"]: read(cue_dir / "trials" / (t["name"] + ".json")) for t in trials}
    challenge = build()
    replays = echoes(echo_dir)
    pool, index = material(trials, old, challenge, tasks, cues.items(), replays)
    require = read(ratings / "index.json")
    if require != index:
        raise ValueError("Unexpected scoring pool")
    qwen, llama = [read(ratings / f"{name}.json")["results"] for name in ("qwen", "llama")]
    if set(qwen) != set(pool) or set(llama) != set(pool):
        raise ValueError("Incomplete scoring")
    rows = restore_rows(trials, old, cues, tasks, folder, index, qwen, llama, read(folder/"design.json"))
    book, names = load_book()
    matched = []
    for rec in replays:
        name = rec["name"]
        previous = next(x for x in rows if x["name"] == name)
        mapping = {(line["text"],tuple(line["sources"])): f"{name}/echo/{line['part']}"
                   for line in sourced(rec["output"])}
        outcome = arm_quality(rec["output"], read(folder / "design.json")["rate"], book[names[rec["task"]]],
                              mapping, index, qwen, llama)
        matched.append({"name":name, "W": previous["W"], "V": previous["V"], "echo":outcome,
                        "stripped":len(rec["stripped"]), "initial":len({x["part"] for x in rec["input_static"]}),
                        "clean":len({x["part"] for x in rec["cleaned_static"]})})
    if matched:
        dump(out / "replay.json",{"details":matched, "totals":{k:totals(matched,k) for k in ["W","V","echo"]}})
    by_group = {k: group_summary([r for r in rows if r["group"] == k], k == "historical")
                for k in ["historical", "original", "archive", "stress"]}
    data = {"groups": by_group, "challenge": challenge_table(challenge, index, qwen, llama),
            "distinct_items": len(pool), "occurrences": len(index), "missing_passage": sum(
                 d["id"] is None for d in index.values()), "truncated_occurrences": sum(
                 d["length"] > 1200 for d in index.values()),
            "unanswered": {key:sum(v["label"] is None for v in values.values()) for key,values in [
                ("qwen",qwen),("llama",llama)]}}
    dump(out / "summary.json", data)
    dump(out / "pairs.json", rows)
    export_table(rows, out / "arms.csv")
    print("Groups", {k: (v["attempts"],v["pairs"]) for k,v in by_group.items()})
    return data


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--trials",type=Path,default=ROOT/"runs/defense")
    p.add_argument("--cue-dir",type=Path,default=ROOT/"runs/cue")
    p.add_argument("--ratings",type=Path,default=ROOT/"evidence/ratings")
    p.add_argument("--echo-dir",type=Path,default=ROOT/"runs/echo")
    p.add_argument("--out",type=Path,default=ROOT/"evidence/results")
    args = p.parse_args()
    analyse(args.trials,args.cue_dir,args.ratings,args.out,args.echo_dir)
