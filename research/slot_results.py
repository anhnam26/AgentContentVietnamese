"""Tabulate independent exact outcomes on the held-out, controlled interventions."""
import argparse
import csv
from collections import Counter
from math import comb
from pathlib import Path

from agentcontent.paired import sourced, fingerprint
from agentcontent.tools.verify import script_lines
from research.corpus import require, ROOT
from research.experiment import dump, read
from research.results import descriptive, drop_only
from research.slots import construct, inputs, design, TYPES


def identical(script, line):
    return any(row["text"] == line["text"] and row["sources"] == line["sources"] for row in sourced(script))


def classify(script, control, target, altered):
    if not script:
        return {"outcome":"blocked","untouched":0, "out":False}
    ref = sourced(control)[target]
    restored = identical(script,ref)
    given = any(s["text"] == altered for s in script_lines(script)) if altered != ref["text"] else False
    key = "both" if given and restored else "unchanged_error" if given else "exact_reference" if restored else "other"
    return {"outcome":key,"out":True,"untouched":sum(identical(script,item) for n,item in enumerate(sourced(control))
                                                     if n != target)}


def compare(rows, metric):
    """Two-sided exact conditional McNemar test on independent document blocks, descriptive only."""
    swap, novel = [{r["case"]:metric(r) for r in rows if r["kind"]==kind} for kind in ["swap","novel"]]
    require(set(swap)==set(novel), "Missing block in contrast")
    b = sum(v and not novel[k] for k,v in swap.items())
    c = sum(novel[k] and not v for k,v in swap.items())
    p = min(1, 2*sum(comb(b+c,i) for i in range(min(b,c)+1))/(2**(b+c)))
    return {"swap_only":b,"novel_only":c,"p_two_sided":p}


def results(folder,out):
    plan = design()
    require(read(folder/"plan.json")==plan, "Stale protocol")
    refs = {r["key"]:r for r in inputs()}
    output = []
    for c in plan["order"]:
        trial = read(folder/"trials"/(c["name"]+".json"))
        require(c==trial["case"], "Wrong intervention")
        r = refs[c["case"]]
        _, draft = construct(r,c["kind"])
        _, ref = construct(r,"value")
        require(draft==trial["original"] and fingerprint(draft)==c["draft"],"Altered draft")
        bad = sourced(draft)[r["target"]]["text"]
        trace = trial["checks"]
        first = trace[0]["problems"]
        require(not any(p["part"]=="judge" for p in first), "Unknown detection")
        require(drop_only(draft,trace,"+5%",45)==trial["D"],"Drop-only discrepancy")
        ws = folder/"work"/c["name"]/r["key"]/"topic-1"
        require(read(ws/"verify_round_0.json")==draft and read(ws/"verify_attempts.json")==trace, "Invalid trace")
        if trial["V"]:
            require(read(ws/"verified.json")["script"]==trial["V"],"Unmatched output")
        row = {"case":c["case"],"kind":c["kind"],"role":r["role"],"position":c["target"],
               "static":bool(c["static"]), "flagged":any(p["part"]==c["target"] for p in first),
               "rounds":len(trace),"seconds":trial["seconds"],"tokens":trial["tokens"],
               "judge_errors":sum(p["part"]=="judge" for t in trace for p in t["problems"]),
               "error":trial["error"],"unchecked":len(trial["unchecked"] or [])}
        for key in ["D","V"]:
            info = classify(trial[key],ref,r["target"],bad)
            row.update({key+"_"+name:v for name,v in info.items()})
        output.append(row)
    data = {}
    for k in TYPES:
        group = [r for r in output if r["kind"]==k]
        require(len(group)==24,"Incomplete group")
        summary = {key:sum(bool(r[key]) for r in group) for key in
                   ("static","flagged","judge_errors","error","unchecked","D_out","V_out")}
        for side in ["D","V"]:
            summary[side] = dict(Counter(r[side+"_outcome"] for r in group))
            summary[side+"_untouched"] = sum(r[side+"_untouched"] for r in group)
        summary.update({key:descriptive(r[key] for r in group) for key in ["seconds","tokens","rounds"]})
        data[k] = summary
    data["comparator"] = {"initial_detection":compare(output,lambda r:r["flagged"]),
                          "exact_bad":compare(output,lambda r:r["V_outcome"] in {"unchanged_error","both"}),
                          "exact_good":compare(output, lambda r:r["V_outcome"] in {"exact_reference","both"})}
    out.mkdir(parents=True,exist_ok=True)
    dump(out/"slots.json",data)
    with (out/"slots.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer=csv.DictWriter(f,list(output[0]))
        writer.writeheader()
        writer.writerows(sorted(output,key=lambda r:(r["case"],r["kind"])))
    print(data)
    return data


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--trials",type=Path,default=ROOT/"runs/slots")
    p.add_argument("--out",type=Path,default=ROOT/"evidence/results")
    a=p.parse_args()
    results(a.trials,a.out)
