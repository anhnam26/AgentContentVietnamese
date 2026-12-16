"""Generate independent, counter-ordered, condition-blind forms and compare two real submissions."""

import argparse
from collections import Counter
import json
from pathlib import Path
from random import Random

from agentcontent.evaluation import store_for
from agentcontent.paired import fingerprint, sourced
from research.design import ROOT, cases
from research.experiment import dump, read
from research.historical import audit

LABELS = ("F", "P", "U", "C")


def unit(task, line):
    return fingerprint([task["name"], line["text"], line["sources"]])[:16]


def units(pairs, tasks):
    pool, mapping = {}, {}
    for i, pair in enumerate(pairs, 1):
        task = tasks[pair["task"]]
        store = store_for(task)
        for field, condition in [("draft", "W"), ("final", "V")]:
            for j, line in enumerate(sourced(pair[field])):
                key = unit(task, line)
                passages = []
                for pid in line["sources"]:
                    source, p = store.passage(pid)
                    if not source or not p:
                        raise ValueError("Missing passage " + pid)
                    passages.append({"id": pid, "title": source["title"], "text": p["text"]})
                record = {"id": key, "text": line["text"], "evidence": passages}
                if pool.setdefault(key, record) != record:
                    raise ValueError("ID collision")
                mapping[f"T{i}-{condition}-{j:02d}"] = key
    return pool, mapping


def agreement(left, right, labels=LABELS):
    if not left or set(left) != set(right):
        raise ValueError("Cần đủ hai bộ nhãn cho cùng các câu")
    if any(v not in labels for v in [*left.values(), *right.values()]):
        raise ValueError("Nhãn không hợp lệ")
    n = len(left)
    matrix = Counter((v, right[k]) for k, v in left.items())
    a, b = Counter(left.values()), Counter(right.values())
    observed = sum(matrix[x, x] for x in labels) / n
    chance = sum(a[x] * b[x] for x in labels) / (n * n)
    kappa = (observed - chance) / (1 - chance) if chance < 1 else None
    return {"n": n, "labels": list(labels), "agreement": observed, "expected": chance, "cohen_kappa": kappa,
            "matrix": [[matrix[x, y] for y in labels] for x in labels],
            "disagreements": sorted(k for k in left if left[k] != right[k])}


def paired_counts(labels, mapping):
    """Pool occurrences only where a task has both a W and a V. Unique ratings are reused."""
    sets = {arm: {k.split("-")[0] for k in mapping if f"-{arm}-" in k} for arm in ("W", "V")}
    keep = sets["W"] & sets["V"]
    result = {"pairs": len(keep)}
    for arm in ("W", "V"):
        rows = [labels[key] for ref, key in mapping.items() if f"-{arm}-" in ref and ref.split("-")[0] in keep]
        n = len(rows)
        result[arm] = {"counts": {k: rows.count(k) for k in LABELS}, "n": n,
                       "full_rate": rows.count("F") / n if n else None}
    result["delta_points"] = ((result["V"]["full_rate"] - result["W"]["full_rate"]) * 100 if keep else None)
    return result


def evaluate_submissions(a, b, pool, mapping):
    if (not all(isinstance(f, dict) and isinstance(f.get("form"), str) for f in (a, b)) or
            {a.get("form"), b.get("form")} != {"A", "B"}):
        raise ValueError("Phải nhập hai phiếu A, B khác nhau")
    if a.get("form") == "B":
        a, b = b, a

    def labels(form):
        if (form.get("batch") != fingerprint(pool) or not isinstance(form.get("answers"), dict) or
                set(form["answers"]) != set(pool)):
            raise ValueError("Sai phiên bản hoặc thiếu câu")
        for v in form["answers"].values():
            if (not isinstance(v, dict) or v.get("label") not in LABELS or
                    not isinstance(v.get("note"), str) or not v["note"].strip()):
                raise ValueError("Cần đủ nhãn và căn cứ cho từng câu")
        return {k: r["label"] for k, r in form["answers"].items()}

    first, second = labels(a), labels(b)
    result = {"batch": fingerprint(pool), "unique": agreement(first, second), "by_condition": {},
              "paired": {"A": paired_counts(first, mapping), "B": paired_counts(second, mapping)}}
    for condition in ("W", "V"):
        ids = [key for key in mapping if f"-{condition}-" in key]
        ac, bc = [{x: form[mapping[x]] for x in ids} for form in (first, second)]
        result["by_condition"][condition] = {"A": dict(Counter(ac.values())), "B": dict(Counter(bc.values())),
                                             **agreement(ac, bc)}
    result["dispute_log"] = [{"unit": key, "text": pool[key]["text"], "A": a["answers"][key],
                              "B": b["answers"][key], "consensus": None, "basis": ""}
                             for key in result["unique"]["disagreements"]]
    return result


def render(out, pool, mapping, group="historical"):
    template = Path(__file__).with_name("form.html").read_text(encoding="utf-8")
    out.mkdir(exist_ok=True, parents=True)
    dump(out / "key" / "mapping.json", mapping)
    for role, seed in [("A", 2411), ("B", 8112)]:
        items = list(pool.values())
        Random(seed).shuffle(items)
        safe = json.dumps(items, ensure_ascii=False).replace("<", r"\u003c")
        page = template.replace("@ROLE@", role).replace("@BATCH@", fingerprint(pool)).replace("@ITEMS@", safe)
        if group != "historical":
            page = page.replace('download.download="Nhan_"', f'download.download="Nhan_{group}_"')
        (out / f"Phieu_{role}.html").write_text(page, encoding="utf-8")
    template = Path(__file__).with_name("reconcile.html").read_text(encoding="utf-8")
    content = json.dumps({"pool":pool,"mapping":mapping,"batch":fingerprint(pool)},ensure_ascii=False)
    (out / "Doi_chieu.html").write_text(template.replace("@REVIEW@",content.replace("<",r"\u003c")),encoding="utf-8")


def batch(group, folder):
    tasks = {t["name"]: t for ts in cases().values() for t in ts}
    if group == "historical":
        pairs = audit()["paired"]
    else:
        from research.score import load_trials
        pairs = [{"task":t["task"],"draft":t["W"].get("final_script"),"final":t["V"].get("final_script")}
                 for t in load_trials(folder) if t["group"] == group]
    return units(pairs, tasks)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path)
    p.add_argument("--group", choices=["historical","original","archive","stress"],default="historical")
    p.add_argument("--trials", type=Path, default=ROOT/"runs/defense")
    p.add_argument("--score", type=Path, nargs=2)
    args = p.parse_args()
    if not args.out:
        args.out = ROOT / "evidence/human"
        if args.group != "historical":
            args.out = args.out / args.group
    pool, mapping = batch(args.group,args.trials)
    if args.score:
        result = evaluate_submissions(*(read(f) for f in args.score), pool, mapping)
        dump(args.out / "agreement.json", result)
        print(json.dumps(result["unique"], ensure_ascii=False))
    else:
        render(args.out, pool, mapping, args.group)
        print(f"{len(pool)} câu duy nhất, {len(mapping)} lượt xuất hiện. Giao riêng từng phiếu A và B.")


if __name__ == "__main__":
    main()
