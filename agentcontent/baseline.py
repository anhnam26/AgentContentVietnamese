"""The group's own 110M Vietnamese model, kept as an evaluation baseline.

It is a pretrained base model (no instruction tuning, no tool calling), so it cannot drive the agent
harness. In the evaluation it gets the same evidence as the open models and continues a news-style
prompt; its sentences are then scored with the same claim checks. This shows why the project moved
from training its own model to building a harness around an open instruction model.
"""

import importlib.util
from pathlib import Path
import sys
import time


class BaselineError(RuntimeError):
    pass


class BaselineModel:
    name = "agentcontent-110m"

    def __init__(self, directory, device="auto"):
        self.directory = Path(directory)
        if not (self.directory / "model.safetensors").exists():
            raise BaselineError(f"Không thấy model 110M tại {self.directory}")
        try:
            import torch
        except ImportError as exc:
            raise BaselineError("Cần cài torch để chạy baseline 110M: pip install -r requirements-optional.txt") from exc
        self.device = ("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device
        self.precision = "bf16" if self.device == "cuda" and torch.cuda.is_bf16_supported() else "fp32"
        exported = self._load_module("agentcontent_110m_generate", self.directory / "generate.py")
        self.model, self.tokenizer = exported.load_export(self.directory, self.device)
        self._generate = exported.generate

    def _load_module(self, name, path):
        scripts = str(self.directory / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)  # generate.py imports its helpers from scripts/
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def complete(self, prompt, max_new_tokens=220, temperature=0.7, seed=20261123):
        started = time.monotonic()
        result = self._generate(self.model, self.tokenizer, prompt, max_new_tokens, temperature, 50, 0.9,
                                seed, self.precision)
        return {"text": result["text"], "seconds": round(time.monotonic() - started, 2),
                "tokens": len(self.tokenizer.encode(result["text"], out_type=int))}


def news_prompt(topic, notes, max_notes=4):
    """A base model only continues text, so the evidence is laid out as the start of a news article."""
    facts = " ".join(note["claim"].rstrip(".") + "." for note in notes[:max_notes])
    return f"{topic['query']}\n{facts}\n"
