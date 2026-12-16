"""Recompute full validation from the bundled safetensors and original held-out binary shards.

No deserialization of pickle files. The optional checkpoint path is used only for SHA-256.
"""
import argparse
from pathlib import Path
import sys
import time

from research.corpus import digest, require, ROOT, read
from research.experiment import dump
from research.training import audit


def run(data, checkpoint=None):
    import torch
    from safetensors.torch import load_file

    folder = ROOT / "models/agentcontent-110m"
    scripts = ROOT / "pretraining/scripts"
    export = audit(folder)
    contract = read(ROOT / "evidence/training/run.json")
    require(digest(data / "binary/manifest.json") == contract["data"]["manifest_sha256"], "manifest")
    for item in read(data / "binary/manifest.json")["shards"]:
        if item["split"] == "validation":
            require(digest(data / item["file"]) == item["sha256"], "validation data")
    for name, sha in contract["source_sha256"].items():
        require(digest(scripts / name) == sha, "Modified source " + name)
    if checkpoint:
        require(digest(checkpoint) == export["checkpoint"]["sha256"], "checkpoint")
    sys.path.insert(0, str(scripts))
    from pretrain_training import evaluate, seed_all
    from pretrain_dataset import CausalTokenDataset
    from pretrain_model import CausalLM

    config = contract["config"]
    require(torch.cuda.is_available() and torch.cuda.is_bf16_supported(), "Requires a BF16-capable CUDA device")
    seed_all(config["training"]["seed"])
    device = torch.device("cuda")
    data_set = CausalTokenDataset(data, split="validation")
    model = CausalLM(config["model"])
    model.load_state_dict(load_file(str(folder / "model.safetensors")), strict=True)
    model.to(device).eval()
    torch.cuda.synchronize()
    start = time.perf_counter()
    print("Replaying full validation (no training).", flush=True)
    result = evaluate(model, data_set, config["training"], device)
    torch.cuda.synchronize()
    elapsed = time.perf_counter() - start
    previous = read(ROOT / "evidence/training/export_check.json")["log"]["full"][-1]
    require(result["tokens"] == previous["tokens"] and result["sequences"] == previous["sequences"], "validation size")
    return {**result, "seconds": elapsed, "torch": torch.__version__, "cuda": torch.version.cuda,
            "device": torch.cuda.get_device_name(), "config": "BF16, microbatch 1, original order and loss chunks",
            "weight_sha256": export["weight_sha256"], "checkpoint_digest_checked": bool(checkpoint),
            "reference_loss": previous["loss"], "absolute_delta": abs(result["loss"] - previous["loss"])}


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("data", type=Path)
    cli.add_argument("--checkpoint", type=Path)
    cli.add_argument("--out", type=Path, default=ROOT / "evidence/training/revalidation.json")
    args = cli.parse_args()
    result = run(args.data, args.checkpoint)
    dump(args.out, result)
    print(result)
