"""Exploratory, source-anchored information retention. This is a lexical proxy.

A match requires every group of cues to occur in a single spoken line. A source
match also requires the designated paragraph in that line's structured citations.
No relation, polarity or entailment is inferred merely from a hit.
"""
import csv
from pathlib import Path
import re
import unicodedata

from agentcontent.evaluation import store_for
from agentcontent.tools.verify import script_lines
from research.design import cases
from research.experiment import dump
from research.design import ROOT


def plain(s):
    value = unicodedata.normalize("NFC", s).casefold()
    # Keep decimals and thousands separators. A 500 cue must not match 1.500.
    return " ".join(re.findall(r"\d+(?:[.,]\d+)+|\w+|%", value))


def hit(text, terms):
    sentence = " " + plain(text) + " "
    return all(any(f" {plain(option)} " in sentence for option in group.split("~"))
               for group in terms.split("|"))


def load_book():
    with Path(__file__).with_name("anchors.tsv").open(encoding="utf-8-sig", newline="") as stream:
        entries = list(csv.DictReader(stream, delimiter="\t"))
    book = {}
    for r in entries:
        group = book.setdefault(r["task"], {})
        if r["id"] in group:
            raise ValueError("Duplicate entry")
        group[r["id"]] = r
    data = cases()
    originals = {f"T{i}": t for i, t in enumerate(data["original"], 1)}
    archive = {f"A{i:02d}": t for i, t in enumerate(data["archive"], 1)}
    names = {}
    for name, task in {**originals, **archive}.items():
        names[task["name"]] = name
        if name.startswith("A"):
            names[task["name"].replace("archive-", "stress-")] = name
        store = store_for(task)
        if sorted(book[name]) != list("abcd"):
            raise ValueError("Expect 4 anchors per task")
        for anchor in book[name].values():
            source, p = store.passage(anchor["passage"])
            if not p or not hit(source["title"] + " " + p["text"], anchor["terms"]):
                raise ValueError(f"Source missing anchor: {anchor}")
    if len(book) != len(originals) + len(archive):
        raise ValueError("Unknown anchor group")
    return book, names


def presence(script, anchors):
    lines = [line for line in script_lines(script) if line["part"] != "cta"] if script else []
    any_hit, cited = {}, {}
    for key, a in anchors.items():
        for line in lines:
            if not hit(line["text"], a["terms"]):
                continue
            any_hit.setdefault(key, []).append(line["part"])
            if a["passage"] in line["sources"]:
                cited.setdefault(key, []).append(line["part"])
    return {"spoken": any_hit, "cited": cited}


def compare(w, v, anchors):
    before, after = [presence(script, anchors) for script in [w, v]]
    changes = {}
    for key in ["spoken", "cited"]:
        left, right = set(before[key]), set(after[key])
        changes[key] = {"retained": sorted(left & right), "lost": sorted(left - right),
                        "added": sorted(right - left), "W": len(left), "V": len(right)}
    return {"W": before, "V": after, "changes": changes}


if __name__ == "__main__":
    anchors, _ = load_book()
    dump(ROOT / "evidence/anchors.json", anchors)
    print("Verified source cues:", len(anchors) * 4)
