"""Build one fully offline demonstration page from the auditable evidence pack."""
import csv
import json
from pathlib import Path
from research.corpus import ROOT, require
from research.design import cases
from research.experiment import read
from research.score import material, load_trials
from research.slots import inputs, construct
from agentcontent.paired import sourced, fingerprint

E = ROOT / "evidence"


def read_csv(file):
    with (E / file).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def experiment_tables():
    rows = read_csv("training/loss_events.csv")
    loss = {name: [[int(r["step"]), float(r["loss"]), int(r["log_line"])] for r in rows if r["event"] == name]
            for name in ("train", "validation_quick", "validation_full")}
    require(sum(map(len, loss.values())) == len(rows), "Unrecognized training measurement")
    return {"loss": loss, "training": read(E / "training/export_check.json"),
            "measure": read(E / "training/revalidation.json"),
            "source": read_csv("corpus/source.csv"), "category": read_csv("corpus/category.csv"),
            "cross": read_csv("corpus/source_category.csv"), "corpus": read(E / "corpus/audit.json"),
            "support": read(E / "results/summary.json")["groups"],
            "ai": read(E / "results/ai_audit.json")["summary"],
            "retained": read(E / "results/qualified_retention.json")["groups"],
            "policy": read(E / "results/policy.json")["summary"]}


def note_tables():
    if not (E / "results/note_control.json").exists():
        return None
    from research.note_control import alternate
    records = {r["key"]: r for r in inputs()}
    detail = []
    for rec in read_csv("results/note_control.csv"):
        r = records[rec["case"]]
        mode, kind = rec["note"], rec["kind"]
        entry = "slots" if mode == "reference" else "note_control"
        filename = rec["case"] + "-" + ("" if mode == "reference" else mode + "-") + kind + ".json"
        tr = read(ROOT / "runs" / entry / "trials" / filename)
        task, draft = construct(r, kind) if mode == "reference" else alternate(r, rec)
        require(draft == tr["original"], "Note experiment draft changed")
        note = task["notes"][r["target"]]["claim"]
        detail.append({**rec, "claim": note, "after": sourced(tr["V"])})
    require(len(detail) == 192, "Incomplete sensitivity table")
    return {"rows": detail, "summary": read(E / "results/note_control.json")["summary"]}


def assemble():
    tasks = {t["name"]: t for ts in cases().values() for t in ts}
    trials = load_trials(ROOT / "runs/defense")
    saved = read(E/"historical.json")["paired"]
    challenge = read(E/"challenge.json")
    pool, index = material(trials, saved, challenge, tasks)
    recorded = read(E/"ratings/index.json")
    require(all(recorded[k] == v for k, v in index.items()), "Invalid index")
    with (E/"results/ai_audit.csv").open(encoding="utf-8-sig",newline="") as f:
        audit = {r["occurrence"]:r for r in csv.DictReader(f)}
    q, ll = (read(E/("ratings/"+name+".json"))["results"] for name in ("qwen","llama"))
    items, references = {}, {}

    def unit(occurrence):
        md = index[occurrence]
        key = md["id"]
        rec, store, _ = pool[key]
        require(fingerprint(rec) == key, "Content hash mismatch")
        ids = []
        for pid in md["pids"]:
            src, p = store.passage(pid)
            uid = md["task"]+"/"+pid
            refs = {"pid":pid, "title":src["title"], "text":p["text"], "domain":src.get("domain","")}
            require(references.setdefault(uid,refs)==refs, "Conflicting paragraph keys")
            ids.append(uid)
        a = audit.get(occurrence)
        if a:
            require(a["item_sha256"] == key, "Label alignment failed")
        items[occurrence] = {"text":rec["câu"],"refs":ids,"hash":key,"static":md["static"],
                            "q":{k:v for k,v in q[key].items() if k != "requests"},
                            "l":{k:v for k,v in ll[key].items() if k != "requests"},
                            "a":{"label":a["AI_label"],"reason":a["AI_rationale"]} if a else None}
        return occurrence

    pairs = read(E/"results/pairs.json")
    policies = {r["name"]:r for r in read(E/"results/policy.json")["details"]}
    for p in pairs:
        tid = p["task"]
        p["policy"] = policies.get(p["name"])
        p["topic"] = {"T3":"Triển lãm tại Việt Nam · đề 3","T4":"Thông tin sự kiện · đề 4"}.get(
            p["anchors"],tasks[tid]["topic"]["query"])
        for k in ("W","V"):
            arm = p[k]
            arm["units"] = [unit(f"{p['name']}/{k}/{line['part']}") for line in arm["per_line"]]
            require(len(arm["units"]) == arm["lines"],"Sourced count changed")
            arm.pop("per_line")
        for key in ("D","cue","threshold","trace"):
            p.pop(key,None)
    for c in challenge:
        unit(c["id"])
    with (E/"results/slots.csv").open(encoding="utf-8-sig",newline="") as f:
        block = list(csv.DictReader(f))
    slots = {}
    extraction={r["id"]:r for r in read(E/"results/binding.json")["rows"]}
    abstention={r["id"]:r for r in read(E/"results/abstain.json")["rows"]}
    for r in inputs():
        key = r["key"]
        vals = []
        for row in (x for x in block if x["case"] == key):
            kind = row["kind"]
            trial = read(ROOT/"runs/slots/trials"/(key+"-"+kind+".json"))
            draft = construct(r,kind)[1]
            require(trial["original"] == draft, "Unexpected slot script")
            given = sourced(draft)[r["target"]]["text"]
            vals.append({**row,"before":given,"after":sourced(trial["V"])})
        slots[key] = {"title":r["title"],"role":r["role"],"source":r["source"],
                      "excerpt":r["excerpts"][r["target"]],"trials":vals,
                      "masked":extraction[key],"control":abstention[key]}
    require(len(items)==624 and len(pairs)==51 and len(challenge)==84 and len(block)==72,"Incomplete demonstration")
    return {"items":items,"refs":references,"pairs":pairs,"challenge":challenge,"slots":slots,
            "anchors":read(E/"anchors.json"),"gate":read(E/"results/gate.json"),
            "explained":read(E/"results/gate_explained.json"), "tables":experiment_tables(),
            "notes":note_tables()}


def build(path=E/"Explorer.html"):
    template = Path(__file__).with_name("explorer.html").read_text(encoding="utf-8")
    payload = json.dumps(assemble(),ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c").replace("&",r"\u0026")
    require(template.count("__RECORDS__")==1, "Placeholder mismatch")
    extra = Path(__file__).with_name("charts.js").read_text(encoding="utf-8")
    require(template.count("__CHARTS__") == 1, "Missing chart extension")
    path.write_text(template.replace("__CHARTS__", extra).replace("__RECORDS__",payload),
                    encoding="utf-8", newline="\n")
    print(path.name,path.stat().st_size)


if __name__ == "__main__":
    build()
