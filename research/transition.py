"""What changed: outcome for each retained, edited, deleted or blocked unit, by rater."""
import csv
from collections import Counter

from research.corpus import require, ROOT
from research.experiment import dump, read
from research.results import descriptive


def aggregate(rows,out):
    groups={}
    for key in ["historical","original","archive","stress"]:
        selected=[r for r in rows if r["group"]==key]
        both=[r for r in selected if r["edits"]]
        detail={}
        for rater in ["llama","desk"]:
            changes=Counter()
            for r in selected:
                old,new = [{v["part"]:v[rater] for v in r[arm]["per_line"]} for arm in ["W","V"]]
                if not r["edits"]:
                    changes.update("blocked_"+label for label in old.values())
                    continue
                e=r["edits"]
                for x,y in e["identical"]:
                    require(old[x]==new[y],"Identical unit changed label")
                    changes["same_"+old[x]]+=1
                for a in e["revised"]:
                    changes["edit_"+old[a["from"]]+"_"+new[a["to"]]]+=1
                changes.update("removed_"+old[x] for x in e["removed"])
                changes.update("added_"+new[y] for y in e["added"])
            detail[rater]=dict(changes)
        detail["both_duration_delta"]=descriptive(r["V"]["duration"]-r["W"]["duration"] for r in both)
        if key!="historical":
            detail["with_draft"]={k:descriptive(r["costs"][k] for r in selected if r["W"]["released"])
                                   for k in ("extra_s","extra_tokens")}
            detail["output_only"]={k:descriptive(r["costs"][k] for r in both)
                                    for k in ("extra_s","extra_tokens","V_s","W_s")}
            detail["v_without_judge"]=[r["name"] for r in both if not r["costs"]["judge_calls"]]
            detail["v_lines_without_any_judge"]=sum(r["V"]["lines"] for r in both if not r["costs"]["judge_calls"])
            detail["D_V"]=dict(Counter(f"{int(r['D']['released'])}/{int(r['V']['released'])}" for r in selected))
        groups[key]=detail
    dump(out/"transitions.json",groups)
    return groups


def report(folder):
    rows=read(folder/"pairs.json")
    with (folder/"ai_audit.csv").open(encoding="utf-8-sig",newline="") as f:
        book={row["item_sha256"]:row["AI_label"] for row in csv.DictReader(f)}
    for r in rows:
        for arm in ["W","V"]:
            for line in r[arm]["per_line"]:
                require(line["label"] is not None,"Llama abstained")
                line.update(llama=line["label"],desk=book[line["id"]])
    return aggregate(rows,folder)


if __name__=="__main__":
    report(ROOT/"evidence/results")
