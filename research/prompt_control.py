"""Exploratory sensitivity check: is a retry benefit specific to the original prompt?

One extra call per pre-specified task/seed. Only the system prompt changes, by
making the expected JSON types explicit. No retries and no approval of this text.
"""
import argparse
from dataclasses import replace
from pathlib import Path
import time

from agentcontent.config import load_agent_config, load_profile
from agentcontent.evaluation import OfflineWeb, prepare
from agentcontent.harness.loop import text_json
from agentcontent.harness.registry import validate
from agentcontent.llm import create_model, ModelError
from agentcontent.paired import fingerprint
from agentcontent.session import open_session
from agentcontent.workflow import SCRIPT_TYPES as CUE, Workflow
from research.design import ROOT, cases
from research.experiment import QWEN, ControlledClient, initial_script, dump, read
from research.score import load_trials


class StopControl(Exception):
    """Leave before downstream write processing or media creation."""


class OneShot(Workflow):
    record = None

    def _structured(self, system, user, schema, validator, phase, attempts=1, soft=None):
        if self.record is not None or phase != "write":
            raise RuntimeError("Control must be a single Write call")
        messages = [{"role": "system", "content": system + CUE}, {"role": "user", "content": user}]
        started = time.monotonic()
        try:
            response = self.session.model.chat(messages, schema=schema)
        except ModelError as exc:
            self.record = {"seconds": time.monotonic() - started, "error": str(exc)[:200],
                           "first_response": None, "passed_checks": False, "tokens": None}
            raise StopControl from exc
        seconds = time.monotonic() - started
        script = initial_script(response.content, self.profile)
        raw, errors = validate(schema, text_json(response.content))
        if not errors:
            errors = list(validator(raw) or [])
        self.record = {"seconds": round(seconds, 4), "error": "", "first_response": script,
                       "passed_checks": not errors, "errors": errors, "tokens": response.prompt_tokens +
                       response.completion_tokens}
        raise StopControl


def run(root, trials, url):
    samples = load_trials(trials)
    source = {t["name"]: t for ts in cases().values() for t in ts}
    client = ControlledClient(url, QWEN)
    cfg, profile = load_agent_config(), load_profile()
    if cfg.harness.explicit_script_types or cfg.harness.strip_citation_echo:
        raise ValueError("Reset exploratory prompt and suffix flags for the reference protocol")
    cfg.model = replace(cfg.model, name=QWEN, base_url=url)
    model = create_model(cfg.model, client=client)
    order = [t["name"] for t in samples]
    plan = {"digest": client.model["digest"], "ollama": client.version, "cue": CUE,
            "main_protocol_sha256": fingerprint(read(trials / "design.json")), "order": order,
            "objective": "One response with a type cue, original .3 temperature, no retries or Verify. "
                         "Check schema and the same pre-tidy static and length constraints. Exploratory only."}
    path = root / "plan.json"
    if path.exists() and read(path) != plan:
        raise ValueError("Different control protocol")
    dump(path, plan)
    try:
        client.warmup()
        for i, row in enumerate(samples, 1):
            file = root / "trials" / (row["name"] + ".json")
            if file.is_file():
                continue
            task = source[row["task"]]
            client.seed = row["seed"]
            client.first = None
            client.requests = []
            work = root / "work" / row["name"]
            prepare(task, work)
            session_cfg = replace(cfg, paths=replace(cfg.paths, runs=str(work)))
            session = open_session(task["name"], interactive=False, verbose=False, model=model, config=session_cfg,
                                   profile=profile, services={"web": OfflineWeb()})
            experiment = OneShot(session)
            try:
                experiment.run(until="write")
            except StopControl:
                pass
            if not experiment.record or len(client.requests) != 1:
                raise RuntimeError("Control is incomplete")
            record = {**experiment.record, "name": row["name"], "requests": client.requests,
                      "seed": row["seed"], "evidence_sha256": fingerprint(task)}
            dump(file, record)
            print(i, row["name"], bool(record["first_response"]), record["passed_checks"], record["error"][:30],
                  flush=True)
    finally:
        model.unload()
        client.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=ROOT / "runs/cue")
    p.add_argument("--trials", type=Path, default=ROOT / "runs/defense")
    p.add_argument("--url", default="http://127.0.0.1:11434")
    args = p.parse_args()
    run(args.out.resolve(), args.trials.resolve(), args.url)
