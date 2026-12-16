"""Verify the 110M export and optionally chart authentic training log events.

Passing --metrics does not change the archived results. Only actual recorded points
are drawn. No interpolation, synthetic steps, quick/full aggregation or smoothing.
"""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import struct

from research.corpus import digest, require
from research.design import ROOT
from research.experiment import dump, read


def count_parameters(c):
    d, h, layers = c["hidden_size"], c["intermediate_size"], c["num_layers"]
    require(c["tie_word_embeddings"], "Expected tied embeddings")
    return c["vocab_size"] * d + layers * (4 * d * d + 3 * d * h + 2 * d) + d


def audit(folder):
    manifest = read(folder / "export-manifest.json")
    summary = read(folder / "training_summary.json")
    config = read(folder / "config.json")
    progress = summary["progress"]
    for item in manifest["files"]:
        path = folder / item["path"]
        require(path.stat().st_size == item["bytes"] and digest(path) == item["sha256"], item["path"])
    with (folder / "model.safetensors").open("rb") as model:
        size, = struct.unpack("<Q", model.read(8))
        header = json.loads(model.read(size))
        header.pop("__metadata__", None)
        nbytes = (folder / "model.safetensors").stat().st_size - model.tell()
    edge = 0
    for t in sorted(header.values(), key=lambda t: t["data_offsets"]):
        start, end = t["data_offsets"]
        require(t["dtype"] == "F32" and start == edge and end - start == math.prod(t["shape"]) * 4, "weight shape")
        edge = end
    n = sum(math.prod(t["shape"]) for t in header.values())
    require(n == manifest["parameters"] == summary["parameters"] == count_parameters(config) and nbytes == edge,
            "parameter count")
    require(summary["source_checkpoint"] == manifest["source_checkpoint"], "checkpoint")
    require(progress["global_step"] == summary["source_checkpoint"]["step"], "step")
    require(progress["best_validation_loss"] == summary["best_observed_full_validation_loss"], "validation")
    return {"files_matched": len(manifest["files"]), "tensor_count": len(header), "parameters": n,
            "float32_payload_bytes": edge, "total_bytes": (folder / "model.safetensors").stat().st_size,
            "weight_sha256": digest(folder / "model.safetensors"), "checkpoint": manifest["source_checkpoint"],
            "training_seconds": progress["training_seconds"], "tokens_seen": progress["tokens_seen"],
            "last_train": {"loss": summary["last_train_loss"], "step": progress["global_step"]},
            "best_full_validation": {"loss": summary["best_observed_full_validation_loss"], "step": None},
            "last_full_eval_step": progress["last_full_eval_step"],
            "available": "Summary only. The step of the best full validation was not recorded in the export."}


EVENTS = {"train": ("Training", "#1b4e79"), "validation_quick": ("Quick validation", "#a85018"),
          "validation_full": ("Full validation", "#08796e")}


def log_rows(file):
    points = []
    for i, line in enumerate(file.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("event") in EVENTS:
            step, loss = row["global_step"], row["loss"]
            require(type(step) is int and step >= 0 and type(loss) in (float, int)
                    and math.isfinite(loss) and loss >= 0, f"Invalid step or loss on line {i}")
            points.append((row["event"], step, loss, i))
    require(points, "No loss events")
    return points


def chart(file, out):
    """One marker per event. Duplicated steps after resumption are kept in the CSV."""
    points = log_rows(file)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "loss_events.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["event", "step", "loss", "log_line"])
        w.writerows(points)
    x_max, y_max = max(1, max(x for _, x, _, _ in points)), max(1, max(y for _, _, y, _ in points)) * 1.05
    counts = Counter(e for e, *_ in points)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="635" viewBox="0 0 1100 635">',
           '<rect width="100%" height="100%" fill="white"/><g font-family="Arial,sans-serif" font-size="17">',
           '<text x="64" y="38" font-size="24" font-weight="bold">Recorded loss by optimizer step</text>']
    for j, (key, (label, color)) in enumerate(EVENTS.items()):
        svg.append(f'<text x="{64+330*j}" y="75" fill="{color}">●  {label}  (n = {counts[key]})</text>')
    for i in range(6):
        x, y = 90 + 190 * i, 535 - 85 * i
        svg.extend([f'<path d="M90,{y}H1040" stroke="#dae1e9"/>',
                    f'<text x="78" y="{y+5}" text-anchor="end">{y_max*i/5:.2f}</text>',
                    f'<text x="{x}" y="564" text-anchor="middle">{round(x_max*i/5):,}</text>'])
    for e, x, y, line in points:
        cx, cy = 90 + 950 * x / x_max, 535 - 425 * y / y_max
        r = 2 if e == "train" else 5
        svg.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r}" fill="{EVENTS[e][1]}" opacity=".8">'
                   f'<title>{e} {x}: {y} (line {line})</title></circle>')
    svg.append(f'<text x="90" y="610" font-size="14">Log SHA-256  {digest(file)}</text></g></svg>')
    (out / "loss.svg").write_text("\n".join(svg), encoding="utf-8")
    return dict(counts)


def match_run(folder, audit_result, log, contract_file):
    """Tie an observation series to this precise export. Reject missing or replayed training steps."""
    contract = read(contract_file)
    summary = read(folder / "training_summary.json")
    events = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    train, quick, full = [[e for e in events if e["event"] == key] for key in EVENTS]
    starts = [e for e in events if e["event"] == "session_start"]
    ends = [e for e in events if e["event"] == "session_end"]
    saved = [e for e in events if e["event"] == "checkpoint" and e.get("final")]
    require(starts and len(starts) == len(ends) and ends[-1]["complete"], "incomplete run")
    require(contract["data"] == summary["data_checksums"] and contract["config"] == summary["training_config"],
            "model data or training configuration")
    require(saved[-1]["sha256"] == audit_result["checkpoint"]["sha256"], "different final checkpoint")
    require([e["global_step"] for e in train] == list(range(1, contract["total_steps"] + 1)), "missing/replayed step")
    require(train[-1]["loss"] == audit_result["last_train"]["loss"] and
            sum(e["tokens"] for e in train) == audit_result["tokens_seen"], "loss or tokens")
    require(full and min(e["loss"] for e in full) == audit_result["best_full_validation"]["loss"], "validation")
    require(ends[-1]["training_seconds"] == audit_result["training_seconds"], "time")
    hashes = {k: digest(ROOT / "pretraining/scripts" / k) for k in starts[0]["actual_source_sha256"]}
    require(all(e["actual_source_sha256"] == hashes for e in starts), "training source hash")
    require(all(hashes[k] == v for k, v in contract["source_sha256"].items()), "training contract")
    best = min(full, key=lambda e: e["loss"])
    last = train[-100:]
    return {"log_sha256": digest(log), "contract_sha256": digest(contract_file), "source_matches": len(hashes),
            "device": starts[0]["device_name"], "sessions": len(starts),
            "end_steps": [e["global_step"] for e in ends], "session_seconds": sum(e["session_seconds"] for e in ends),
            "steps": len(train), "quick_evaluations": len(quick), "full_evaluations": len(full),
            "initial_train_loss": train[0]["loss"], "last_step_targets": train[-1]["tokens"],
            "last_step_sequences": train[-1]["samples"], "last_step_lr": train[-1]["learning_rate"],
            "weighted_train_loss": sum(e["loss"] * e["tokens"] for e in train) / audit_result["tokens_seen"],
            "last100_weighted": sum(e["loss"] * e["tokens"] for e in last) / sum(e["tokens"] for e in last),
            "peak_allocated_gib": max(e["peak_vram_gib"] for e in train),
            "best_full_step": best["global_step"], "quick_sequences": sorted({e["sequences"] for e in quick}),
            "best_quick_loss": min(e["loss"] for e in quick),
            "full": [{k: e[k] for k in ("global_step", "loss", "tokens", "sequences", "perplexity")} for e in full]}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model", type=Path, default=ROOT / "models/agentcontent-110m")
    p.add_argument("--metrics", type=Path)
    p.add_argument("--contract", type=Path)
    p.add_argument("--out", type=Path, default=ROOT / "evidence/training")
    args = p.parse_args()
    result = audit(args.model)
    if args.metrics:
        if args.contract:
            result["log"] = match_run(args.model, result, args.metrics, args.contract)
            result["best_full_validation"]["step"] = result["log"]["best_full_step"]
            result["available"] = "Matched history, training contract and final checkpoint hash."
        print(chart(args.metrics, args.out))
    dump(args.out / "export_check.json", result)
    print(result)
