"""Offline paired experiment on a pinned model. No automatic pull, TTS or posting.

Run from the project root with python -m research.experiment --out runs/paired-new
"""
import argparse
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import time
from urllib.parse import urlparse

import httpx

from agentcontent.config import load_agent_config, load_profile
from agentcontent.harness.registry import validate
from agentcontent.harness.loop import text_json
from agentcontent.llm import create_model
from agentcontent.paired import fingerprint, run_paired
from agentcontent.tools.verify import SCRIPT_SCHEMA
from agentcontent.workflow import tidy_script
from research.design import FROZEN_NOW, SEEDS, cases, design

QWEN = "qwen3:4b-instruct"
DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"


def dump(file, value):
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(file)


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


class ControlledClient:
    """Set sampler seed and freeze the timestamp embedded in the Write prompt."""

    def __init__(self, base, name, context=16384):
        if urlparse(base).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Use a local Ollama server")
        self.client = httpx.Client(trust_env=False, timeout=360)
        self.get = self.client.get
        self.seed = 0
        self.base = base.rstrip("/")
        self.model = next((d for d in self.get(self.base + "/api/tags").json()["models"] if d["name"] == name), None)
        if not self.model or (name == QWEN and self.model["digest"] != DIGEST):
            raise ValueError("Check the local model name and digest")
        self.version = self.get(self.base + "/api/version").json()["version"]
        self.context = context
        self.first = None
        self.requests = []

    def warmup(self):
        r = self.client.post(self.base + "/api/generate", json={"model": self.model["name"], "prompt": "",
                             "options": {"num_ctx": self.context}, "keep_alive": "10m", "stream": False})
        r.raise_for_status()

    def post(self, url, *, json, **kwargs):
        payload = deepcopy(json)
        if url.endswith("/api/chat"):
            payload["options"]["seed"] = self.seed
            system = payload["messages"][0]
            system["content"] = re.sub(r"(?m)Thời điểm hiện tại: [^\n]*$",
                                       f"Thời điểm hiện tại: {FROZEN_NOW}.", system["content"])
        response = self.client.post(url, json=payload, **kwargs)
        if url.endswith("/api/chat") and not response.is_success:
            self.requests.append({"request_sha256": fingerprint(payload), "http_status": response.status_code,
                                  "stage": "tools" if "tools" in payload else "script" if payload.get("format") ==
                                  SCRIPT_SCHEMA else "judge",
                                  "prompt_eval_count": None, "eval_count": None})
        if url.endswith("/api/chat") and response.is_success:
            data = response.json()
            if self.first is None and payload.get("format") == SCRIPT_SCHEMA:
                self.first = data["message"]["content"]
            record = {k: data.get(k) for k in ("total_duration", "eval_duration", "prompt_eval_duration",
                                                "load_duration", "prompt_eval_count", "eval_count", "done_reason")}
            record.update(request_sha256=fingerprint(payload), stage="tools" if "tools" in payload else "script" if
                          payload.get("format") == SCRIPT_SCHEMA else "judge", response_sha256=fingerprint(data["message"]["content"]))
            self.requests.append(record)
        return response

    def close(self):
        self.client.close()


def initial_script(text, profile):
    obj, errors = validate(SCRIPT_SCHEMA, text_json(text or ""))
    if errors:
        return None
    return tidy_script(obj, keep_tags=profile.publish.hashtags)


def run(out, url):
    cfg, profile = load_agent_config(), load_profile()
    if cfg.harness.explicit_script_types or cfg.harness.strip_citation_echo:
        raise ValueError("Reset exploratory prompt and suffix flags for the reference protocol")
    cfg.model = replace(cfg.model, name=QWEN, base_url=url)
    client = ControlledClient(url, QWEN)
    model = create_model(cfg.model, client=client)
    plan = {"seeds": list(SEEDS), "fixed_time_text": FROZEN_NOW, "tasks": design(), "model": QWEN,
            "digest": client.model["digest"], "quantization": client.model["details"]["quantization_level"],
            "ollama": client.version, "context": cfg.model.num_ctx, "temperature": cfg.model.temperature,
            "max_tokens": cfg.model.max_tokens, "think": cfg.model.think, "judge_temperature": 0,
            "rate": profile.voice.rate, "min_seconds": profile.content.min_seconds, "max_seconds": profile.content.max_seconds,
            "protocol": "First schema response, accepted Write draft, then Verify/Rewrite on that draft. "
                        "Independent post-hoc scoring excluded. No output = no delivered information."}
    planfile = out / "design.json"
    if planfile.exists() and read(planfile) != plan:
        raise ValueError("Different protocol in output directory")
    dump(planfile, plan)
    groups = cases()
    try:
        client.warmup()
        for group, tasks in groups.items():
            for seed in SEEDS if group == "original" else SEEDS[:1]:
                for task in tasks:
                    name = f"{group}-{seed}-{task['name']}"
                    file = out / "trials" / (name + ".json")
                    if file.exists():
                        if read(file)["evidence_sha256"] != fingerprint(task):
                            raise ValueError("Incompatible saved trial")
                        continue
                    client.seed = seed
                    client.requests = []
                    client.first = None
                    folder = out / "work" / f"{group}-{seed}"
                    if (folder / "qwen3-4b-instruct" / task["name"]).exists():
                        folder = out / "work" / f"{group}-{seed}-retry-{time.time_ns()}"
                    # Avoid unloading after each task. All inputs to the two arms are identical.
                    class Writer:
                        chat = model.chat
                        name = QWEN
                    before, after = run_paired(QWEN, [task], cfg, profile, folder, model=Writer())
                    before.pop("workspace")
                    after.pop("workspace")
                    if not after["calls"]:
                        raise RuntimeError(f"Missing inference or judge data: {name}")
                    # Keep the first attempt, including transport failures. Never sample until success.
                    if after["tokens"] is None or after.get("judge_errors"):
                        print("Unobserved usage or verdict retained", name, flush=True)
                    first = initial_script(client.first, profile)
                    dump(file, {"name": name, "task": task["name"], "group": group, "seed": seed,
                                "evidence_sha256": fingerprint(task), "first_response": first,
                                "W": before, "V": after, "requests": client.requests})
                    print(name, "W", before["output_lines"], "V", after["output_lines"],
                          "s", after["seconds"], flush=True)
    finally:
        model.unload()
        client.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--url", default="http://127.0.0.1:11434")
    args = p.parse_args()
    run(args.out.resolve(), args.url)
