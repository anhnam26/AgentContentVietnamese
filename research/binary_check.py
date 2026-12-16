"""Verify the local training streams against the manifest and document boundaries."""
import argparse
from collections import Counter
from pathlib import Path

from research.corpus import digest, require, read, ROOT
from research.experiment import dump


def verify(data):
    import numpy as np
    import pyarrow.parquet as pq
    import sentencepiece as spm

    root = ROOT / "models/agentcontent-110m"
    export = read(root / "training_summary.json")
    tokenizer = root / "tokenizer.model"
    path = data / "binary/manifest.json"
    require(digest(path) == export["data_checksums"]["manifest_sha256"], "manifest")
    require(digest(tokenizer) == export["data_checksums"]["tokenizer_sha256"], "tokenizer")
    processor = spm.SentencePieceProcessor(model_file=str(tokenizer))
    manifest = read(path)
    clean = {c["sha256"]: c["path"] for c in read(data / "clean/manifest.json")["files"]}
    summary, results = {k: Counter() for k in ["train", "validation"]}, []
    for index, item in enumerate(manifest["shards"]):
        file, off = data / item["file"], data / item["documents_file"]
        fp = data / clean.pop(item["source_sha256"])
        require(digest(file) == item["sha256"] and digest(off) == item["documents_sha256"]
                and digest(fp) == item["source_sha256"], "local file digest")
        offsets = pq.ParquetFile(off).read()
        starts, ends = [offsets[k].to_numpy() for k in ["start", "end"]]
        ids = np.memmap(file, mode="r", dtype=item["dtype"])
        n = item["tokens"]
        require(len(ids) == n + item["padding_tokens"] == item["stored_tokens"]
                == item["context_length"] * item["sequences"] + 1, "length")
        require(starts[0] == 0 and ends[-1] == n and np.all(starts[1:] == ends[:-1])
                and np.all(ends > starts), "offsets")
        require(np.all(ids[ends - 1] == processor.eos_id()), "EOS")
        require(np.all(ids[n:] == processor.pad_id()) and np.max(ids) < processor.vocab_size(), "padding or range")
        pf = pq.ParquetFile(fp)
        pos = [j * (len(ends) - 1) // 5 for j in range(6)]
        # Read just the relevant Parquet row groups to bound memory.
        start, count = 0, 0
        for group in range(pf.num_row_groups):
            stop = start + pf.metadata.row_group(group).num_rows
            selected = [i for i in pos if start <= i < stop]
            if selected:
                sample = pf.read_row_group(group, columns=["text", "id"])
                for i in selected:
                    text = sample["text"][i - start].as_py()
                    tokens = ids[starts[i]:ends[i] - 1].tolist()
                    require(sample["id"][i - start].as_py() == offsets["id"][i].as_py()
                            and processor.encode(text) == tokens and processor.decode(tokens) == text, "round-trip")
                    count += 1
            start = stop
        pf.close()
        require(count == 6, "sample count")
        summary[item["split"]].update(shards=1, tokens=n, pad=item["padding_tokens"], sequences=item["sequences"],
                                      checked_eos=len(ends), round_trip=count, shifted_targets=n - 1)
        results.append({k: item[k] for k in ["file", "sha256", "tokens", "padding_tokens", "documents"]})
        if index % 16 == 15:
            print(index + 1, "verified", flush=True)
    require(not clean and len(results) == 128, "incomplete stream set")
    require(summary["train"]["shifted_targets"] == export["progress"]["tokens_seen"], "training total")
    return {"manifest_sha256": digest(path), "all_passed": True, "totals": summary, "files": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "evidence/corpus/binary_check.json")
    args = parser.parse_args()
    result = verify(args.data)
    dump(args.out, result)
    print(result["totals"])
