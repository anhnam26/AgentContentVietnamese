"""Separate, prospective sensitivity run after the main 24 matched triples.

Keep the draft, Qwen seed, cited evidence and four non-target notes fixed.
Only change the target note sent to Rewrite. A reference-like note may make
verbatim repair unusually easy. Reuse the original runs for that baseline.
"""
import argparse
from pathlib import Path
from random import Random

from agentcontent.evaluation import store_for
from agentcontent.paired import fingerprint, sourced
from agentcontent.tools.verify import static_check
from research.corpus import ROOT, require
from research.experiment import QWEN, DIGEST
from research.slots import SEED, EXPECTED, TYPES, construct, run, inputs

ORDER_SEED = 751924
VARIANTS = [("passage", k) for k in TYPES] + [("copied_error", k) for k in TYPES[1:]]


def alternate(record, spec):
    mode, kind = spec["note"], spec["kind"]
    require((mode, kind) in VARIANTS, "Unexpected manipulation")
    task, draft = construct(record, kind)
    j = record["target"]
    # The production writer sees the notes rather than the whole article.
    # Initial source checks see the same paragraph in every condition.
    before = task["notes"][j]["claim"]
    after = (record["excerpts"][j]["text"] if mode == "passage" else sourced(draft)[j]["text"])
    require(before == record["control"] and before != after, "Target note was not changed")
    task["notes"][j]["claim"] = after
    return task, draft


def design():
    rows = []
    for record in inputs():
        for mode, kind in VARIANTS:
            case = record["key"]
            row = {"name": f"{case}-{mode}-{kind}", "note": mode, "kind": kind, "case": case}
            task, draft = alternate(record, row)
            original_task, original_draft = construct(record, kind)
            require(original_draft == draft and original_task["sources"] == task["sources"], "Unpaired evidence")
            differences = [i for i, (x, y) in enumerate(zip(task["notes"], original_task["notes"], strict=True))
                           if x != y]
            require(differences == [record["target"]], "Only change the designated note")
            row.update(target=sourced(draft)[record["target"]]["part"], draft=fingerprint(draft),
                       task=fingerprint(task), static=static_check(store_for(task), draft))
            rows.append(row)
    Random(ORDER_SEED).shuffle(rows)
    return {"file": EXPECTED, "model": QWEN, "digest": DIGEST, "seed": SEED, "order_seed": ORDER_SEED,
            "design": "24 documents x (three raw-passage notes + two notes copying the erroneous line). "
                      "Reuse the primary 72 trials as the reference-note baseline. No rerolling. "
                      "No copied-error control when the slot is correct, as it would equal the baseline.",
            "primary": "Track verbatim recovery with the original ordered citations, unchanged faulty text "
                       "anywhere in spoken output, blocks and retention of the four non-target lines.",
            "sensitivity": "Accept either the reference sentence OR the original full cited excerpt after "
                           "normalizing case, punctuation and spaces, with original citation. Count a "
                           "normalized faulty sentence anywhere separately. Never infer semantic correctness "
                           "from numeric overlap. Keep other outputs for inspection.",
            "check": "Compare first checks and D to their baseline, report mismatches. Use the full denominator "
                     "24 in each cell. Tabulate tokens, seconds and all failed outputs.", "order": rows}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=ROOT / "runs/note_control")
    p.add_argument("--url", default="http://127.0.0.1:11434")
    p.add_argument("--plan", action="store_true")
    args = p.parse_args()
    run(args.out.resolve(), args.url, args.plan, plan=design(), prepare_input=alternate)
