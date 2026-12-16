"""Reproduce derived evidence from shipped observations without inference or live services.

This never rewrites the reference files. It verifies the supplied 110M export and
logs, reconciles aggregate corpus statistics and recomputes the paired outcomes.
Recreating the full preprocessing run or calculating new model outputs is separate.
"""
import argparse
from collections import Counter, defaultdict
import contextlib
import csv
import io
from pathlib import Path
import shutil

from research import (
    abstain, binding, challenge, desk, explorer, gate_results, historical, media_audit,
    note_results, policy, qualified_retention, results, retention, review, slot_results, training, transition,
)
from research.corpus import ROOT, digest, require
from research.experiment import read, dump

EVIDENCE = ROOT / "evidence"
RUNS = ROOT / "runs"
GROUPS = ("historical", "original", "archive", "stress")
NUMBERS = ("train_docs", "train_tokens", "validation_docs", "validation_tokens", "documents", "tokens")


def corpus_totals(source):
    """Reconcile both marginals against each source x category cell and the shard inventory."""
    def table(name):
        with (source / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    totals = Counter()
    indexes = {col: defaultdict(Counter) for col in ("source", "category")}
    cells = set()
    for row in table("source_category"):
        pair = row["source"], row["category"]
        require(pair not in cells, "Duplicate corpus cell")
        cells.add(pair)
        numbers = {k: int(row[k]) for k in NUMBERS}
        require(min(numbers.values()) >= 0 and
                numbers["train_docs"] + numbers["validation_docs"] == numbers["documents"] and
                numbers["train_tokens"] + numbers["validation_tokens"] == numbers["tokens"],
                "Inconsistent corpus split")
        totals.update(numbers)
        for key, index in indexes.items():
            index[row[key]].update(numbers)
    for key, index in indexes.items():
        rows = table(key)
        expected = {r[key]: {k: int(r[k]) for k in NUMBERS} for r in rows}
        require(len(rows) == len(expected) and expected == index, "Incorrect corpus marginal: " + key)
    shards = read(source / "shards.json")
    audit = read(source / "audit.json")
    require(len({r["documents_file"] for r in shards}) == audit["shards"] == len(shards), "Missing shard")
    for split in ("train", "validation"):
        for field, suffix in (("documents", "docs"), ("tokens", "tokens")):
            n = sum(r[field] for r in shards if r["split"] == split)
            require(n == totals[split + "_" + suffix] == audit[split + "_" + field], "Shard sum mismatch")
    return dict(totals)


def verify_training(dst):
    folder = ROOT / "models/agentcontent-110m"
    src = EVIDENCE / "training"
    log = src / "metrics.jsonl"
    result = training.audit(folder)
    result["log"] = training.match_run(folder, result, log, src / "run.json")
    result["best_full_validation"]["step"] = result["log"]["best_full_step"]
    result["available"] = "Matched history, training contract and final checkpoint hash."
    measurement = read(src / "revalidation.json")
    require(measurement["weight_sha256"] == result["weight_sha256"] and
            measurement["reference_loss"] == result["log"]["full"][-1]["loss"] and
            measurement["absolute_delta"] == abs(measurement["reference_loss"] - measurement["loss"]),
            "Full validation evidence mismatch")
    training.chart(log, dst)
    dump(dst / "export_check.json", result)


def regenerate(out, media=True):
    out.mkdir(parents=True, exist_ok=False)
    dest = out / "results"
    dest.mkdir()
    totals = corpus_totals(EVIDENCE / "corpus")
    verify_training(out / "training")
    dump(out / "historical.json", historical.audit())
    dump(out / "challenge.json", challenge.build())
    dump(out / "anchors.json", retention.load_book()[0])
    results.analyse(RUNS / "defense", RUNS / "cue", EVIDENCE / "ratings", dest)
    desk.report(RUNS / "defense", dest)
    transition.report(dest)
    qualified_retention.report(dest)
    policy.summarize(RUNS / "defense", dest)
    gate_results.results(RUNS / "research_gate", dest)
    gate_results.results(RUNS / "gate_explained", dest, explain=True)
    slot_results.results(RUNS / "slots", dest)
    if (EVIDENCE / "results/note_control.json").exists():
        note_results.report(RUNS / "slots", RUNS / "note_control", dest)
    binding.compute(RUNS / "binding", dest)
    abstain.combine(RUNS / "abstain", dest)
    if media:
        dump(dest / "media.json", media_audit.audit())
    for group in GROUPS:
        pool, mapping = review.batch(group, RUNS / "defense")
        folder = out / "human" / ("" if group == "historical" else group)
        review.render(folder, pool, mapping, group)
    explorer.build(out / "Explorer.html")
    return totals


def comparison(out, reference=EVIDENCE):
    rows = []
    for path in sorted(out.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out)
        target = reference / rel
        status = "missing reference"
        if target.is_file():
            status = "different"
            if digest(path) == digest(target):
                status = "identical"
            elif path.suffix == ".json" and read(target) == read(path):
                status = "equal JSON"
            elif (path.suffix in {".csv", ".svg", ".html"} and
                  path.read_text(encoding="utf-8-sig") == target.read_text(encoding="utf-8-sig")):
                status = "equal text"
        rows.append({"file": rel.as_posix(), "status": status, "sha256": digest(path)})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New directory. Existing directories are refused.")
    parser.add_argument("--skip-media", action="store_true", help="explicitly omit the ffprobe check")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.exists() or any(out.is_relative_to(p) for p in (EVIDENCE, RUNS, ROOT / "models", ROOT / "data")):
        parser.error("Choose a fresh directory outside the archived observations")
    if not args.skip_media and not shutil.which("ffprobe"):
        parser.error("ffprobe is not on PATH. Use --skip-media to omit the video check explicitly.")
    with contextlib.redirect_stdout(io.StringIO()):
        totals = regenerate(out, media=not args.skip_media)
    detail = comparison(out)
    bad = [r["file"] for r in detail if r["status"] in {"different", "missing reference"}]
    report = {"files": detail, "corpus_totals": totals, "media_checked": not args.skip_media, "mismatches": bad}
    dump(out / "reproduction.json", report)
    print("Corpus marginals, full log and export reconciled.", totals)
    print("Recomputed", len(detail), "files", dict(Counter(r["status"] for r in detail)))
    if args.skip_media:
        print("Video verification skipped by option.")
    if bad:
        parser.exit(1, "Mismatch: " + ", ".join(bad) + "\n")
    print("OK  Full comparison written to", out / "reproduction.json")


if __name__ == "__main__":
    main()
