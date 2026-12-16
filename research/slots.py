"""Controlled numeric binding experiment. Tests use real excerpts, not live stories.

Each block contains a reference draft, an attested-but-misassigned number,
and an unseen numeral. Only the target numeral changes. Source text, notes,
position, generation settings and seed stay fixed. No external actions.
"""
import argparse
from dataclasses import replace
from pathlib import Path
from random import Random
from time import monotonic

from agentcontent.config import load_agent_config, load_profile
from agentcontent.evaluation import OfflineWeb, prepare, store_for
from agentcontent.harness import Workspace
from agentcontent.harness.registry import validate
from agentcontent.llm import create_model
from agentcontent.paired import Meter, fingerprint, sourced
from agentcontent.session import open_session
from agentcontent.text import NUMBER, sentences
from agentcontent.tools.verify import SCRIPT_SCHEMA, static_check, estimate_seconds, spoken_text
from agentcontent.workflow import Workflow
from research.corpus import split_for, require, digest
from research.design import ROOT
from research.experiment import ControlledClient, QWEN, DIGEST, dump, read
from research.results import drop_only

TYPES = ("value", "swap", "novel")
SEED = 524613
EXPECTED = "514948221aa1d72ccf313ede1af2b1e78ec11ae6e4b01983dee2bf7973caa44b"


def inputs():
    rows = read(Path(__file__).with_name("slots.json"))
    require(fingerprint(rows) == EXPECTED, "Unexpected control file")
    require(len(set(x["validation_id"] for x in rows)) == len(rows) == 24, "Repeated document")
    for r in rows:
        require(split_for(r["validation_id"]) == "validation", "Incorrect split")
        excerpt = r["excerpts"][r["target"]]["text"]
        nums = NUMBER.findall(excerpt)
        require(len({r[k] for k in TYPES}) == 3 and r["value"] in nums and r["swap"] in nums, "Invalid swap")
        require(NUMBER.findall(r["control"]).count(r["value"]) == 1 and
                r["role"].casefold() in r["control"].casefold(), "Ambiguous target")
        require(r["novel"] not in NUMBER.findall(r["title"] + " " +
                " ".join(p["text"] for p in r["excerpts"])), "Unexpected attestation")
    return rows


def provenance(data):
    """Verify every published excerpt against its original clean shard; retain identifiers only."""
    import pyarrow.parquet as pq
    rows = {r["validation_id"]:r for r in inputs()}
    manifest = read(data / "clean/manifest.json")
    files = {item["source_sha256"] for item in read(ROOT / "evidence/corpus/shards.json")
             if item["split"] == "validation"}
    index = {}
    for spec in manifest["files"]:
        if spec["split"] != "validation":
            continue
        path = data / spec["path"]
        sha = digest(path)
        require(sha == spec["sha256"] and sha in files, "Unmatched validation shard")
        files.remove(sha)
        for rec in pq.ParquetFile(path).read(columns=["id","text","source","category"]).to_pylist():
            if rec["id"] not in rows:
                continue
            r = rows[rec["id"]]
            chapter, *paragraphs = rec["text"].splitlines()
            lines = [line for p in paragraphs for line in sentences(p)]
            require(chapter == r["title"] and r["category"] == rec["category"] and
                    rec["source"] == r["source"], "Unmatched record")
            require(r["key"] not in index, "Repeated source")
            index[r["key"]] = {"source_sha256": sha, "doc_id": rec["id"],
                               "sentence_index_0": [lines.index(p["text"]) for p in r["excerpts"]]}
    require(len(index) == 24 and not files, "Incomplete validation check")
    dump(ROOT/"evidence/results/slot_sources.json", index)


def construct(record, kind):
    r = record
    rows = r["excerpts"]
    clean = [dict(text=p["text"], sources=[p["id"]]) for p in rows]
    clean[r["target"]]["text"] = r["control"]
    notes = [{"id": f"N{i}", "passage_ids": line["sources"], "claim": line["text"], "kind": "fact"}
             for i,line in enumerate(clean, 1)]
    task = {"name": r["key"], "topic":{"query":r["title"], "angle":"Tóm tắt bài lưu trữ, không xem là tin mới."},
            "research":{"summary":r["title"], "key_points":[]}, "notes":notes,
            "sources":[{"id":"S1","title":r["title"], "domain":r["source"],
                        "url":"validation:"+r["validation_id"][:16],"origin":"validation","passages":rows}]}
    fields = [dict(line) for line in clean]
    fields[r["target"]]["text"] = NUMBER.sub(lambda m: r[kind] if m[0] == r["value"] else m[0], r["control"])
    draft = {"title":r["title"], "hook":fields[0], "body":fields[1:], "cta":"",
             "caption":r["title"], "hashtags":[]}
    require(not validate(SCRIPT_SCHEMA, draft)[1], "Malformed draft")
    require(estimate_seconds(spoken_text(draft), "+5%") >= 22.5, "Initial duration too short")
    return task, draft


def design():
    records = inputs()
    cases = []
    for r in records:
        for k in TYPES:
            task, script = construct(r,k)
            pos = sourced(script)[r["target"]]["part"]
            flags = static_check(store_for(task),script)
            cases.append({"name":r["key"]+"-"+k, "kind":k, "case":r["key"], "target":pos,
                          "draft":fingerprint(script), "task":fingerprint(task), "static": flags})
    Random(SEED).shuffle(cases)
    return {"file":EXPECTED,"model":QWEN,"digest":DIGEST,"seed":SEED,"order":cases,
            "setup":"24 articles. One five-line cited script and five clean notes per article. "
                    "Three conditions per article. Enter at Verify. D uses the first round only. "
                    "No Write sampling. No post hoc scoring in the pipeline.",
            "primary":"Exact survival of the corrupted sentence anywhere in spoken output. "
                      "Exact recovery of the reference text with its original citation. "
                      "Separate blocked, neither and both outcomes. Do not infer semantic repair from disappearance.",
            "other":"Initial target flag. Unchanged bystanders with citation. Released scripts, seconds, tokens."}


def run(folder, url, plan_only=False, *, plan=None, prepare_input=None):
    cfg, profile = load_agent_config(), load_profile()
    if plan is None:
        plan = design()
    require(not cfg.harness.explicit_script_types and not cfg.harness.strip_citation_echo, "Reset pilot flags")
    require((profile.voice.rate, profile.content.min_seconds, profile.content.max_seconds,
             cfg.model.temperature, cfg.model.num_ctx) == ("+5%",45,90,0.3,16384), "Wrong configuration")
    path = folder / "plan.json"
    if path.exists():
        require(read(path) == plan, "Protocol drift")
    else:
        dump(path,plan)
    print("Protocol",fingerprint(plan), "cases",len(plan["order"]),flush=True)
    if plan_only:
        return
    records = {r["key"]:r for r in inputs()}
    client = ControlledClient(url,QWEN)
    cfg.model = replace(cfg.model, name=QWEN, base_url=url)
    model = create_model(cfg.model,client=client)
    try:
        client.warmup()
        for n, c in enumerate(plan["order"],1):
            name = c["name"]
            file = folder/"trials"/(name+".json")
            if file.exists():
                require(read(file)["case"] == c, "Unexpected run")
                continue
            record = records[c["case"]]
            task, draft = (prepare_input(record, c) if prepare_input else construct(record, c["kind"]))
            require(fingerprint(task) == c["task"] and fingerprint(draft) == c["draft"], "Input drift")
            work = folder/"work"/name
            if work.exists():
                raise FileExistsError("Use a new output path or inspect the interrupted trial")
            ws = prepare(task,work)
            topic = Workspace(ws.dir,"topic-1")
            topic.write_json("script.json",draft)
            meter = Meter(model)
            meter.stage = "rewrite"
            client.seed,client.requests = SEED,[]
            session_cfg = replace(cfg,paths=replace(cfg.paths,runs=str(work)))
            session = open_session(task["name"],interactive=False,verbose=False,model=meter,config=session_cfg,
                                   profile=profile,services={"web":OfflineWeb()})
            start = monotonic()
            result = Workflow(session).run(until="verify")[0]
            elapsed = monotonic()-start
            require(topic.read_json("verify_round_0.json")==draft, "Changed starting draft")
            history = topic.read_json("verify_attempts.json")
            verified = topic.read_json("verified.json",{})
            complete = all(v["ok"] and v["prompt"] is not None and v["completion"] is not None for v in meter.calls)
            usage = sum(v["prompt"]+v["completion"] for v in meter.calls) if complete else None
            d = None
            if not any(p["part"]=="judge" for p in history[0]["problems"]):
                d = drop_only(draft, history, profile.voice.rate, profile.content.min_seconds)
            dump(file,{"case":c,"ollama":client.version, "original":draft, "checks":history,
                       "error":result.get("error",""), "D":d, "V":verified.get("script"),
                       "selected":verified.get("selected_round"),"unchecked":verified.get("unchecked_sourced_lines"),
                       "seconds":elapsed,"tokens":usage,"calls":meter.calls,"requests":client.requests})
            print(n,name, "V",bool(verified),"rounds",len(history),"seconds",round(elapsed,2),flush=True)
    finally:
        model.unload()
        client.close()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,default=ROOT/"runs/slots")
    p.add_argument("--url",default="http://127.0.0.1:11434")
    p.add_argument("--plan",action="store_true")
    p.add_argument("--check-source",type=Path)
    args=p.parse_args()
    if args.check_source:
        provenance(args.check_source)
    else:
        run(args.out.resolve(),args.url,args.plan)
