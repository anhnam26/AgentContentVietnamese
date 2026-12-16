"""Follow-up only: paired Verify replay after removing echoed structured citation suffixes.

Eligibility uses the saved Write script alone. Reuse original W, compare with the
already observed V. No new drafting, fact insertion or selective re-sampling.
"""
import argparse
from dataclasses import replace
from pathlib import Path
from time import monotonic

from agentcontent.config import load_agent_config, load_profile
from agentcontent.evaluation import OfflineWeb, prepare, store_for
from agentcontent.harness import Workspace
from agentcontent.llm import create_model
from agentcontent.paired import Meter, fingerprint, sourced
from agentcontent.session import open_session
from agentcontent.tools.verify import static_check, strip_citation_echo, estimate_seconds, spoken_text
from agentcontent.workflow import Workflow
from research.design import cases, ROOT
from research.experiment import ControlledClient, dump, read, QWEN
from research.score import load_trials


def eligible(folder):
    tasks = {t["name"]: t for group in cases().values() for t in group}
    rows = []
    for trial in load_trials(folder):
        w = trial["W"].get("final_script")
        if not w:
            continue
        task = tasks[trial["task"]]
        store = store_for(task)
        cleaned, stripped = strip_citation_echo(store, w)
        if not stripped:
            continue
        rows.append((trial, task, {"name":trial["name"], "seed":trial["seed"], "draft":trial["W"]["draft_sha256"],
                                  "stripped":stripped, "input_static":static_check(store,w),
                                  "cleaned_static":static_check(store,cleaned), "clean_hash":fingerprint(cleaned)}))
    return rows


def run(folder, out, url):
    inputs = eligible(folder)
    cfg, profile = load_agent_config(), load_profile()
    if cfg.harness.explicit_script_types or cfg.harness.strip_citation_echo:
        raise ValueError("Reset exploratory prompt and suffix flags for the reference protocol")
    client = ControlledClient(url, QWEN)
    cfg.model = replace(cfg.model, name=QWEN, base_url=url)
    cfg.harness = replace(cfg.harness, strip_citation_echo=True)
    model = create_model(cfg.model, client=client)
    plan = {"digest":client.model["digest"],"ollama":client.version,"selected":[info for _,_,info in inputs],
            "description":"Post-hoc diagnostic. Verify the saved W after stripping only resolved duplicate markers."}
    path = out / "plan.json"
    if path.exists() and read(path) != plan:
        raise ValueError("Changed intervention")
    dump(path, plan)
    try:
        client.warmup()
        for trial, task, info in inputs:
            name = info["name"]
            target = out / "trials" / (name + ".json")
            if target.is_file():
                continue
            work = out / "work" / name
            if work.exists():
                raise FileExistsError("Preserve interrupted runs and choose another output directory.")
            ws = prepare(task, work)
            topic = Workspace(ws.dir, "topic-1")
            topic.write_json("script.json", trial["W"]["final_script"])
            client.seed = info["seed"]
            client.requests = []
            meter = Meter(model)
            meter.stage = "rewrite"
            config = replace(cfg, paths=replace(cfg.paths, runs=str(work)))
            session = open_session(task["name"],interactive=False,verbose=False,model=meter,config=config,
                                   profile=profile,services={"web": OfflineWeb()})
            start = monotonic()
            result = Workflow(session).run(until="verify")[0]
            elapsed = monotonic() - start
            if fingerprint(topic.read_json("verify_round_0.json")) != info["clean_hash"]:
                raise ValueError("Wrong starting draft")
            script = topic.read_json("verified.json",{}).get("script")
            costs = sum(c["prompt"]+c["completion"] for c in meter.calls) if all(c["ok"] for c in meter.calls) else None
            output = {**info, "task":task["name"], "error":result.get("error",""), "seconds":elapsed, "tokens":costs,
                      "calls":meter.calls,"requests":client.requests, "original_V":trial["V"]["completed"],
                      "output":script,"lines":len(sourced(script)), "checks":topic.read_json("verify_attempts.json"),
                      "duration": estimate_seconds(spoken_text(script),profile.voice.rate) if script else None}
            dump(target,output)
            print(name, "markers", len(info["stripped"]), "V", trial["V"]["completed"],
                  "replay", bool(script), "lines", len(sourced(script)), flush=True)
    finally:
        model.unload()
        client.close()


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--trials",type=Path,default=ROOT/"runs/defense")
    p.add_argument("--out",type=Path,default=ROOT/"runs/echo")
    p.add_argument("--url",default="http://127.0.0.1:11434")
    args = p.parse_args()
    run(args.trials.resolve(),args.out.resolve(),args.url)
