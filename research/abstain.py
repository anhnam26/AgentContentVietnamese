"""No-answer sensitivity analysis, matched to the 24 numeric binding questions.

Only the subject, time, category or role in each masked question changes. No listed value
answers the changed question from its cited excerpt. This is a post-hoc diagnostic.
"""
import argparse
import csv
import json
from pathlib import Path
from random import Random
from collections import Counter

from agentcontent.paired import fingerprint
from research.binding import records, payload, run, QWEN, DIGEST, PROMPT, SEED
from research.corpus import ROOT, require
from research.experiment import read, dump
from research.results import descriptive

SUBSTITUTIONS = [
    ("Robusta","Liberica"),("Năm 2021","Năm 2022"),("khô đậu tương","lúa mì"),
    ("dệt may","đồ điện tử"),("hai khu vực","hai trường"),("Công ty vàng bạc đá quý Sài Gòn - SJC","DOJI"),
    ("Sở giao dịch NHNN","Vietcombank"),("xuất khẩu gạo","xuất khẩu cà phê"),
    ("Thái Sơn Nam TP.HCM","Hà Nội"),("Apple","Qualcomm"),("bánh rán","bánh bao"),
    ("Tại thị trường Ý","Tại thị trường Pháp"),
    ("Đọc hiểu","Nghe hiểu"),("vòng thi các cấp","vòng thi quốc tế"),
    ("thu thuần","lợi nhuận sau thuế"),("chung cư","đất nông nghiệp"),
    ("trưng bày triển lãm","trao giải nhất"),("tôm","cua biển"),("lớp 12","lớp 10"),
    ("Luton","Arsenal"),("Việt Nam","Thái Lan"),("thuế tiêu dùng","thuế thu nhập cá nhân"),
    ("xe thương mại","xe máy"),("American Bitcoin","MicroStrategy")
]


def changed():
    base=records()
    altered={}
    for num,(old,new) in enumerate(SUBSTITUTIONS,1):
        k=f"B{num:02}"
        sample=base[k]
        q=sample["question"]
        require(q.count(old)==1 and new.casefold() not in sample["passage"].casefold(),k+" invalid mutation")
        altered[k]={**sample,"question":q.replace(old,new),"old":old,"new":new}
    require(len(altered)==24,"Missing unsupported cases")
    return altered


def protocol(samples):
    order=[{"id":k,"reverse":rev,"input":fingerprint(payload(row,rev))}
           for k,row in sorted(samples.items()) for rev in (False,True)]
    Random(SEED).shuffle(order)
    return {"model":QWEN,"digest":DIGEST,"seed":SEED,"prompt":PROMPT,"order":order,"records":fingerprint(samples),
            "objective":"One explicit unsupported substitution in each B question. Same excerpt and options as "
                        "binding. Count two explicit ? answers, two matching numbers, mixed answers, missing. "
                        "A numeric proposal is released only when both orders agree on one number. "
                        "No training, no automatic replacement, no human ratings."}


def combine(folder,out):
    samples=changed()
    spec=protocol(samples)
    require(read(folder/"plan.json")==spec,"Stale test")
    rows=[]
    for k,r in samples.items():
        seconds=0
        preds=[]
        for reverse in (False,True):
            trial=read(folder/"trials"/(k+("-r" if reverse else "-f")+".json"))
            require(trial["task"]==next(t for t in spec["order"] if t["id"]==k and t["reverse"]==reverse),
                    "Wrong task")
            seconds+=trial["seconds"]
            try:
                answer=json.loads(trial["raw"]).get("value")
            except (ValueError,AttributeError):
                answer=None
            preds.append(answer if answer in r["options"]+["?"] else None)
        status=("missing" if None in preds else "both_abstain" if preds==["?","?"] else
                "same_number" if preds[0]==preds[1] else "mixed")
        rows.append({"id":k,"question":r["question"],"original":r["old"],"replacement":r["new"],
                     "forward":preds[0],"reverse":preds[1],"status":status,"seconds":seconds})
    stats={"counts":dict(Counter(r["status"] for r in rows)),
           "individual_abstentions":sum(r[f]=="?" for r in rows for f in ("forward","reverse")),
           "seconds":descriptive(r["seconds"] for r in rows)}
    dump(out/"abstain.json",{"plan":fingerprint(spec),"summary":stats,"rows":rows})
    with (out/"abstain.csv").open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(stats)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--folder",type=Path,default=ROOT/"runs/abstain")
    parser.add_argument("--out",type=Path,default=ROOT/"evidence/results")
    parser.add_argument("--url",default="http://127.0.0.1:11434")
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--plan",action="store_true")
    a=parser.parse_args()
    if a.plan or a.run:
        samples=changed()
        run(a.folder,a.url,a.plan,protocol=protocol(samples),samples=samples)
    else:
        combine(a.folder,a.out)
