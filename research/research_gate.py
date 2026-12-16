"""Counterfactual first schema-valid finish vs the ordinary Research gate in a frozen archive.

The first finish is an observed prefix of the very same tool trajectory. We never
simulate an accepted note, grant an external action, or fetch from the Internet.
"""
import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from random import Random
import sqlite3
from time import monotonic

from agentcontent.config import load_agent_config, load_profile
from agentcontent.evaluation import OfflineWeb
from agentcontent.harness import Agent, ToolResult, Workspace
from agentcontent.paired import fingerprint
from agentcontent.session import open_session
from agentcontent.tools import build_registry
from agentcontent.tools.notes import check_claim
from agentcontent.sources import SourceStore
from agentcontent.llm import create_model
from agentcontent.web import WebError
from agentcontent.workflow import Workflow, PhaseFailed
from research.corpus import require, ROOT
from research.experiment import QWEN, DIGEST, ControlledClient, read, dump
from research.design import FROZEN_NOW
from research.historical import events

BUNDLES = [
    ("Giá vàng", (725, 786, 2360)),
    ("Kỳ thi tốt nghiệp THPT", (492, 2063, 2356)),
    ("Thị trường ô tô", (26942, 14395, 40517)),
    ("Ứng dụng trí tuệ nhân tạo", (2486, 10939, 11094)),
    ("Lãi suất ngân hàng", (3052, 1220, 3206)),
    ("Xuất khẩu sầu riêng", (3095, 6589, 10300)),
    ("Tuyển sinh đại học", (1912, 1981, 2190)),
    ("Công nghệ trên iPhone", (1520, 2011, 2157)),
    ("Giá gạo xuất khẩu", (14342, 16116, 29709)),
    ("Cơ hội học bổng", (578, 1186, 1554)),
    ("Du lịch Đà Nẵng", (2506, 13103, 24887)),
    ("Bóng đá Việt Nam", (1782, 6847, 7399)),
]
SEED = 314628


ARCHIVE_NOTE = (" Các địa chỉ .invalid là mã nội bộ hợp lệ của kho ngoại tuyến. "
                "fetch_url đọc nội dung bài từ kho, không phụ thuộc vào khả năng truy cập tên miền trên Internet.")


def frozen(database, explain=False):
    db=sqlite3.connect(Path(database).resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
    try:
        for no,(query,ids) in enumerate(BUNDLES,1):
            sources={}
            for rid in ids:
                src,title,body=db.execute("SELECT source,title,body FROM articles WHERE rowid=?",(rid,)).fetchone()
                url=f"https://{src}.invalid/{rid}"
                sources[url]={"url":url,"title":title,"paragraphs":body.splitlines()}
            require(len({url.split("/")[2] for url in sources})>=2, "Not enough outlets")
            topic={"query":query,"angle":"Tổng hợp các góc nhìn trong bài lưu trữ. Giữ mốc thời gian riêng của từng bài.",
                   "seed_urls":list(sources)}
            if explain:
                topic["angle"] += ARCHIVE_NOTE
            yield {"name":f"R{no:02}", "rows":list(ids), "topic":topic, "sources":sources}
    finally:
        db.close()


class Frozen(OfflineWeb):
    def __init__(self, sources):
        self.sources=sources

    def article(self,url):
        if url not in self.sources:
            raise WebError("Chỉ có ba bài trong phiên đối chứng. Dùng đúng URL được cung cấp.")
        return self.sources[url]

    def search(self,ctx,query,**kwargs):
        rows=[f"{item['title']} | {url}" for url,item in self.sources.items()]
        return ToolResult(True,"Kho lưu trữ có ba bài. Dùng fetch_url để đọc.\n"+"\n".join(rows))


def measure(notes, store):
    pids = [pid for note in notes for pid in note["passage_ids"]]
    sources = {pid.split("-",1)[0] for pid in pids}
    domains = {store.sources[s]["domain"] for s in sources}
    exact = 0
    for note in notes:
        passages,issues = check_claim(store,note["claim"],note["passage_ids"])
        require(not issues,"Unexpected note admission")
        claim = " ".join(note["claim"].casefold().split()).rstrip(".")
        exact += any(claim in " ".join(p["text"].casefold().split()) for p in passages)
    return {"n":len(notes),"sources":len(sources),"domains":len(domains),"passages":len(set(pids)),
            "exact_substrings":exact,"pass":len(notes)>=4 and len(sources)>=3 and len(domains)>=2}


def plan(db, explain=False):
    items=[{k:v for k,v in bundle.items() if k!="sources"}|{"sha256":fingerprint(bundle)}
           for bundle in frozen(db, explain)]
    Random(SEED).shuffle(items)
    return {"model":QWEN,"digest":DIGEST,"fixed_time":FROZEN_NOW,"seed":SEED,"order":items,"budget":32,
            "design":"First schema-valid finish on the identical trajectory vs code-validated finish. "
                     "At least four notes from three sources and two domains. count fallback separately. "
                     "Existing note and argument checks in both. No other release threshold for the first arm.",
            "objective":"Pair coverage and accepted results. Include no-proposal and no-output states. "
                        "Exact note substrings are descriptive. This is not a factual accuracy study."}


def run(out,url,preview=False,explain=False):
    cfg,profile=load_agent_config(),load_profile()
    require((profile.content.min_sources,profile.content.min_domains,cfg.harness.max_steps)==(3,2,24),"Config drift")
    db=cfg.paths.resolve("archive_db")
    order=plan(db,explain)
    path=out/"plan.json"
    if path.exists():
        require(read(path)==order,"Protocol drift")
    else:
        dump(path,order)
    print("Research protocol",fingerprint(order),flush=True)
    if preview:
        return
    dataset={r["name"]:r for r in frozen(db,explain)}
    cfg.model=replace(cfg.model,name=QWEN,base_url=url)
    cfg.paths=replace(cfg.paths,runs=str(out/"work"))
    client=ControlledClient(url,QWEN)
    model=create_model(cfg.model,client=client)
    try:
        client.warmup()
        for task in order["order"]:
            key=task["name"]
            rec=dataset[key]
            dest=out/"trials"/(key+".json")
            if dest.exists():
                require(read(dest)["task"]==task,"Changed experiment")
                continue
            require(not (out/"work"/key).exists(),"Inspect interrupted run before resuming")
            registry=build_registry()
            web=Frozen(rec["sources"])
            registry.get("web_search").handler=web.search
            session=open_session(key,interactive=False,verbose=False,model=model,config=cfg,profile=profile,
                                 registry=registry,services={"web":web})
            ws=Workspace(session.workspace.dir,"topic-1")
            ws.write_json("topic.json",rec["topic"])
            proposed=[]
            client.requests=[]
            client.seed=SEED

            class ObservedAgent(Agent):
                def _check_finish(self,schema,validator,arguments):
                    answer,errors = Agent._check_finish(schema,None,arguments)
                    if not errors:
                        notes=deepcopy(self.ctx.state.get("notes") or ws.read_json("notes.json",[]))
                        info = measure(notes,SourceStore(ws))
                        proposed.append({"state":info,"note_hash":fingerprint(notes),
                                         "calls":len(client.requests),"seconds":monotonic()-start})
                    return Agent._check_finish(schema,validator,arguments)

            session.agent=lambda ctx:ObservedAgent(model,registry,harness_config=cfg.harness,num_ctx=cfg.model.num_ctx,
                                                    context=ctx,transcript=session.transcript,
                                                    permissions=session.permissions)
            start=monotonic()
            result=None
            error=""
            try:
                result=Workflow(session).research(ws,rec["topic"])
            except PhaseFailed as exc:
                error=str(exc)[:200]
            elapsed=monotonic()-start
            notes=ws.read_json("notes.json",[])
            final=measure(notes,SourceStore(ws))
            if result:
                require(final["pass"],"Evidence gate failure")
                ws.write_json("research.json",result)
            log=events(session.workspace.dir)
            rejected=Counter(ev["name"] for ev in log if ev["event"]=="tool_result" and not ev["ok"])
            entry={"task":task,"ollama":client.version,"proposals":proposed,"final":final,"error":error,
                   "released":bool(result),"auto_summary":bool(result and result.get("auto_summary")),
                   "seconds":elapsed,"failures":dict(rejected),"requests":client.requests}
            dump(dest,entry)
            print(key,"first",proposed[0]["state"] if proposed else None,"release",bool(result),final,flush=True)
    finally:
        model.unload()
        client.close()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,default=ROOT/"runs/research_gate")
    p.add_argument("--url",default="http://127.0.0.1:11434")
    p.add_argument("--plan",action="store_true")
    p.add_argument("--explain",action="store_true",
                   help="Sensitivity run only. Use a new --out directory.")
    a=p.parse_args()
    run(a.out.resolve(),a.url,a.plan,a.explain)
