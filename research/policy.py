"""Reconstruct the selected candidate from saved rounds, including static-only fallbacks.

No historical log is rewritten. Verify each inferred choice against the recorded output.
Report model-call subtotals for D. This is not elapsed time for a separately executed D.
"""
import argparse
from collections import Counter
import csv
from pathlib import Path

from agentcontent.evaluation import store_for
from agentcontent.paired import sourced
from agentcontent.tools.verify import static_check, spoken_text
from agentcontent.workflow import Workflow
from research.corpus import ROOT, require
from research.design import cases
from research.desk import load_notes
from research.experiment import read, dump
from research.historical import events
from research.results import plan_trace, drop_only, descriptive
from research.score import material, load_trials


def replay(trial, folder, task, index, labels):
    checks, _ = plan_trace(trial,folder)
    w=trial["W"].get("final_script")
    v=trial["V"].get("final_script")
    name=trial["name"]
    c=trial["V"]["calls"]
    first=c[:len(trial["W"]["calls"])]
    prefix=c[len(first):]
    ws=next((folder/"work").glob(f"{trial['group']}-{trial['seed']}*/qwen3-4b-instruct/{trial['task']}"))/"topic-1"
    store=store_for(task)
    recorded=[e for e in events(ws.parent) if e["event"]=="structured_output"]
    rewrites=iter(recorded[len(first):])
    chosen=best=None
    rounds=[]
    offset=0
    for attempt,check in enumerate(checks):
        draft=read(ws/f"verify_round_{attempt}.json")
        require(check["attempt"]==attempt,"Missing round")
        errors=check["problems"]
        flags=static_check(store,draft)
        require(not flags or flags==errors,"Static rules or evidence have changed")
        require(not any(p["part"]=="judge" for p in errors),"Unknown verdict")
        if attempt:
            require(offset<len(prefix) and prefix[offset]["stage"]=="rewrite","No rewrite before next round")
            # A round with static flags has no separating judge calls. Consume up to
            # three structured attempts, including a final soft acceptance.
            for _ in range(3):
                event=next(rewrites)
                require(prefix[offset]["stage"]=="rewrite","Unexpected call stage")
                offset+=1
                if event["ok"]:
                    break
        n=0
        while offset<len(prefix) and prefix[offset]["stage"]=="judge":
            require(prefix[offset]["ok"],"Unexpected retry")
            n+=1
            offset+=1
        require(n==(0 if flags else len(sourced(draft))),"Judge coverage does not reconcile")
        kept=Workflow._drop_unsupported(draft,errors) if errors else draft
        row={"i":attempt,"static_only":bool(flags),"calls":n,"source_lines":len(sourced(draft)),
             "kept":len(sourced(kept)),"units":len(spoken_text(kept).split()) if kept else 0}
        rounds.append(row)
        if not errors:
            require(attempt==len(checks)-1,"Unexpected extra round")
            chosen=(row,kept)
            break
        if kept and (best is None or row["units"]>best[0]["units"]):
            best=(row,kept)
    require(offset==len(prefix),f"Unreconciled calls {name}")
    chosen=chosen or best
    if v:
        require(chosen and chosen[1]==v,"Could not recover the selected round for "+name)
    d=drop_only(w,checks,"+5%",45)
    lookup={(r["text"],tuple(r["sources"])):index[name+"/W/"+r["part"]]["id"] for r in sourced(w)}
    raters=[labels[lookup[(r["text"],tuple(r["sources"]))]]["label"] for r in sourced(d)]
    elapsed={}
    for arm,calls in (("W",first),("D",first+prefix[:rounds[0]["calls"]] if rounds else first),("V",c)):
        elapsed[arm+"_seconds"]=sum(r["seconds"] for r in calls)
        elapsed[arm+"_tokens"]=(sum(r["prompt"]+r["completion"] for r in calls) if
            all(r["ok"] and r["prompt"] is not None and r["completion"] is not None for r in calls) else None)
        elapsed[arm+"_calls"]=len(calls)
    unchecked=bool(v and chosen[0]["static_only"])
    return {"name":name,"group":trial["group"],"rounds":rounds,"output":bool(v),
            "inferred_round":chosen[0]["i"] if v else None,"retained_static":unchecked,
            "unchecked":len(sourced(v)) if unchecked else 0,"cited":len(sourced(v)),
            "D_total":len(raters),"D_F":raters.count("F"),"timing":elapsed}


def summarize(folder,out):
    trials=load_trials(folder)
    tasks={t["name"]: t for ls in cases().values() for t in ls}
    pool,index=material(trials,read(ROOT/"evidence/historical.json")["paired"],[],tasks)
    labels=load_notes(pool)
    result=[replay(t,folder,tasks[t["task"]],index,labels) for t in trials]
    summary={}
    for group in ("original","archive","stress"):
        r=[v for v in result if v["group"]==group]
        c=Counter(v["inferred_round"] for v in r if v["output"])
        summary[group]={"selected":dict(c),"static_fallbacks":sum(v["retained_static"] for v in r),
                        "cited":sum(v["cited"] for v in r),"unchecked":sum(v["unchecked"] for v in r),
                        "D_total":sum(v["D_total"] for v in r),"D_F":sum(v["D_F"] for v in r),
                        "cost":{k:descriptive(v["timing"][k] for v in r) for k in r[0]["timing"]}}
    dump(out/"policy.json",{"note":"Inferred by replay. Call times exclude I/O outside model requests.",
                           "summary":summary,"details":result})
    with (out/"policy.csv").open("w",encoding="utf-8-sig",newline="") as file:
        records=[{**{k:v for k,v in row.items() if k not in ("rounds","timing")},**row["timing"]} for row in result]
        writer=csv.DictWriter(file,list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    for k,v in summary.items():
        print(k,{a:b for a,b in v.items() if a!="cost"})
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--trials",type=Path,default=ROOT/"runs/defense")
    p.add_argument("--out",type=Path,default=ROOT/"evidence/results")
    a=p.parse_args()
    summarize(a.trials,a.out)
