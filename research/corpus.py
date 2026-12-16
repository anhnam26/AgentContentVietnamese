"""Audit the pinned public training handoff without publishing any source article.

python -m research.corpus PATH/TO/DataProcessed/pretrain_ready --out evidence/corpus
Requires pyarrow and sentencepiece (requirements-optional.txt).
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
REVISION = "3048c0f3f8add3171459884b8b791fc98c8e94b7"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def split_for(doc_id):
    number = int(hashlib.sha256(("20260929:" + doc_id).encode()).hexdigest()[:8], 16)
    return "validation" if number % 10000 < 50 else "train"


def check_offsets(ids, offsets, expected):
    require(len(ids) == len(offsets["id"]) > 0 and ids == offsets["id"], "misaligned document IDs")
    require(len(offsets["start"]) == len(offsets["end"]) == len(ids), "offset row count")
    edge, sizes = 0, []
    for start, end in zip(offsets["start"], offsets["end"]):
        require(start == edge and end > start, "gap, overlap, or empty document")
        sizes.append(end - start)
        edge = end
    require(edge == expected, "token count")
    return sizes


def write_table(out, name, columns, totals):
    with (out / name).open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow([*columns, "train_docs", "train_tokens", "validation_docs",
                         "validation_tokens", "documents", "tokens"])
        for key, (a, b, c, d) in sorted(totals.items(), key=lambda kv: (-sum(kv[1][1::2]), kv[0])):
            writer.writerow([*key, a, b, c, d, a + c, b + d])


def audit(data, out, root=ROOT):
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    import sentencepiece as spm

    export = root / "models/agentcontent-110m"
    training = read(export / "training_summary.json")
    bm = data / "binary/manifest.json"
    checks = training["data_checksums"]
    require(digest(bm) == checks["manifest_sha256"], "wrong training manifest")
    tokenizer = export / "tokenizer.model"
    require(digest(tokenizer) == checks["tokenizer_sha256"], "wrong tokenizer")
    processor = spm.SentencePieceProcessor(model_file=str(tokenizer))
    manifest = read(bm)
    clean = {f["sha256"]: f for f in read(data / "clean/manifest.json")["files"]}
    require(manifest["complete"] and len(clean) == len(manifest["shards"]) == 128, "incomplete input")
    db = sqlite3.connect((root / "data/archive.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        archive = dict(db.execute("SELECT doc_id, title FROM articles"))
    finally:
        db.close()
    task_ids, prefixes = set(), set()
    archive_citations = 0
    for task in (root / "data/eval_tasks").glob("*.json"):
        sample = read(task)
        idx = {s["id"]: s["url"].split(":", 1)[1] for s in sample["sources"] if s["url"].startswith("archive:")}
        for source in sample["sources"]:
            if source["id"] in idx:
                short = idx[source["id"]]
                matches = [doc for doc, title in archive.items() if doc.startswith(short) and title == source["title"]]
                require(len(matches) == 1, "ambiguous archive reference")
                task_ids.add(matches[0])
            else:
                prefixes.update(p["text"][:100] for p in source["passages"] if len(p["text"]) >= 100)
        archive_citations += sum(pid.split("-")[0] in idx for note in sample["notes"] for pid in note["passage_ids"])
    totals = [defaultdict(lambda: [0, 0, 0, 0]) for _ in range(3)]
    split_stats, offline, snapshots = Counter(), Counter(), Counter()
    tests = ("id", "clean_sha256", "dedup_sha256", "duplicate_cluster")
    held_out = {key: set() for key in tests}
    violations = Counter({key: 0 for key in tests})
    sampled, mismatches = 0, 0
    table = []
    pattern = "|".join(re.escape(s) for s in sorted(prefixes))
    web_hits = Counter({"train": 0, "validation": 0})
    # Process validation first to keep memory proportional to 0.5% of the corpus.
    for item in sorted(manifest["shards"], key=lambda f: f["split"] != "validation"):
        spec = clean.pop(item["source_sha256"])
        split = item["split"]
        path = data / spec["path"]
        offsets_path = data / item["documents_file"]
        require(digest(path) == spec["sha256"], f"clean shard {path.name}")
        require(digest(offsets_path) == item["documents_sha256"], f"offsets {offsets_path.name}")
        require(spec["split"] == split and item["tokenizer_sha256"] == checks["tokenizer_sha256"], "provenance")
        pf = pq.ParquetFile(path)
        cols = pf.read(columns=[*tests, "benchmark_overlap", "source", "category"]).to_pydict()
        require(len(cols["id"]) == item["documents"] == spec["rows"], "document count")
        sizes = check_offsets(cols["id"], pq.ParquetFile(offsets_path).read().to_pydict(), item["tokens"])
        require(not any(cols["benchmark_overlap"]), "retained benchmark flag")
        # Check the tokenizer and EOS convention at six positions per shard.
        texts = pf.read(columns=["text"]).column("text")
        web_hits[split] += pc.sum(pc.match_substring_regex(texts, pattern)).as_py()
        for i in sorted({j * (len(sizes) - 1) // 5 for j in range(6)}):
            sampled += 1
            mismatches += len(processor.encode(texts[i].as_py())) + 1 != sizes[i]
        del texts
        for key, values in held_out.items():
            if split == "validation":
                values.update(cols[key])
            else:
                violations[key] += sum(value in values for value in cols[key])
        j = 0 if split == "train" else 2
        for doc_id, source, cat, size in zip(cols["id"], cols["source"], cols["category"], sizes):
            require(split_for(doc_id) == split, "split assignment")
            cat = unicodedata.normalize("NFC", cat or "").strip() or "(missing)"
            for cube, key in zip(totals, [(source,), (cat,), (source, cat)]):
                cell = cube[key]
                cell[j] += 1
                cell[j + 1] += size
            if doc_id in archive:
                offline[split] += 1
            if doc_id in task_ids:
                snapshots[split] += 1
        split_stats[split + "_documents"] += len(sizes)
        split_stats[split + "_tokens"] += sum(sizes)
        table.append({k: item[k] for k in ["split", "documents_file", "documents_sha256", "documents",
                                            "tokens", "padding_tokens", "source_sha256"]} | {"source": spec["path"]})
        pf.close()
    require(not clean and not mismatches, "unmatched shards or tokenizer check failed")
    require(dict(split_stats) == read(data / "reports/independent_verification.json")["totals"], "manifest totals")
    require(split_stats["train_tokens"] - 64 == training["progress"]["tokens_seen"], "train token accounting")
    for group in read(data / "reports/corpus_summary.json")["by_source"]:
        col = 0 if group["split"] == "train" else 2
        require(totals[0][group["source"],][col] == group["documents"], "source totals")
    info = {"revision": REVISION, **checks, **split_stats, "shards": len(table), "sampled_lengths": sampled,
            "length_mismatches": mismatches, "validation_unique": {k: len(v) for k, v in held_out.items()},
            "train_intersections_with_validation": dict(violations), "archive_documents": len(archive),
            "archive_matches": dict(offline), "snapshot_archive_ids": len(task_ids),
            "snapshot_matches": dict(snapshots), "note_citations_to_archive": archive_citations,
            "verbatim_web_prefixes_100_chars": len(prefixes), "web_prefix_document_hits": dict(web_hits),
            "distinct_category_labels": len(totals[1]),
            "columns": "end minus start, including EOS, excluding padding. Category labels are NFC, trimmed.",
            "limits": "Stored hashes, assigned groups and registered benchmark flags. No semantic dedup guarantee."}
    out.mkdir(parents=True, exist_ok=True)
    for kind, obj in [("audit", info), ("shards", table)]:
        (out / (kind + ".json")).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for dims, cube in zip([["source"], ["category"], ["source", "category"]], totals):
        write_table(out, "_".join(dims) + ".csv", dims, cube)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "evidence/corpus")
    args = parser.parse_args()
    audit(args.data, args.out)
