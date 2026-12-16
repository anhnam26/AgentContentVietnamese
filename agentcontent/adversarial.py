"""Adversarial check of the two verification layers.

Sentences that passed verification are altered in exactly one way (negation, named entity, number, a
number swapped for another number of the same passage, time) and checked again against the same cited
passages. A good verifier rejects every altered sentence and keeps the unaltered ones (control).
"""

import random
import re

from agentcontent.text import NUMBER, tokens

CATEGORIES = ("control", "negation", "entity", "number", "number_swap", "time")
LABELS = {"control": "Câu gốc (đối chứng)", "negation": "Sai phủ định", "entity": "Sai thực thể",
          "number": "Sai số liệu (số mới)", "number_swap": "Sai số liệu (số khác trong nguồn)",
          "time": "Sai thời gian"}

# First matching pattern wins; each flips the polarity of the main clause.
NEGATIONS = ((" đã ", " đã không "), (" sẽ ", " sẽ không "), (" đang ", " không còn "), (" được ", " không được "),
             (" là ", " không phải là "), (" có ", " không có "), (" tăng ", " không tăng "),
             (" giảm ", " không giảm "))
TIME_WORDS = (("hôm nay", "hôm qua"), ("hôm qua", "hôm nay"), ("sáng nay", "chiều qua"), ("chiều nay", "sáng qua"),
              ("tối nay", "tối qua"), ("tối qua", "tối nay"), ("năm ngoái", "năm tới"), ("năm nay", "năm ngoái"),
              ("tuần trước", "tuần sau"), ("tuần này", "tuần trước"), ("tháng trước", "tháng sau"),
              ("tháng này", "tháng trước"), ("trước khi", "sau khi"), ("sau khi", "trước khi"),
              ("sắp tới", "vừa qua"), ("vừa qua", "sắp tới"))
DATE = re.compile(r"\b(?:(?:ngày|tháng|năm)\s+\d{1,4}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{1,2}h\d{0,2}|\d{4})\b")
EDGE = ".,;:!?\"“”'()[]…-–"


def _folded(text):
    return " ".join(tokens(text))


def entities(text):
    """Runs of two or more capitalised words (Vietnamese proper names such as "Hà Nội", "Bộ Y" of "Bộ Y tế").
    The first word of the text is skipped: it is capitalised because it starts the sentence."""
    runs, current = [], []

    def flush():
        if len(current) > 1:
            runs.append(" ".join(current))
        current.clear()
    for index, word in enumerate(text.split()):
        bare = word.strip(EDGE)
        if index > 0 and bare[:1].isupper():
            current.append(bare)
            if word.rstrip(EDGE) != word:  # punctuation after the word ends the name
                flush()
        else:
            flush()
    flush()
    return list(dict.fromkeys(runs))


def negate(text):
    padded = f" {text} "
    for old, new in NEGATIONS:
        index = padded.find(old, 1)
        if index > 0:
            return (padded[:index] + new + padded[index + len(old):]).strip()
    return None


def swap_entity(text, evidence, pool, rng):
    """Replace a name of the sentence (one the evidence attests, when possible) with another name found in
    the task's passages. A name from the same passage keeps the word overlap high, as a real mix-up would."""
    present = _folded(evidence)
    names = sorted(entities(text), key=lambda n: _folded(n) not in present)
    if not names:
        return None
    sentence = _folded(text)
    candidates = sorted({n for n in pool if _folded(n) not in sentence})
    if not candidates:
        return None
    return text.replace(names[0], rng.choice(candidates), 1)


def _change_digit(number):
    digits = [i for i, c in enumerate(number) if c.isdigit()]
    first = digits[0]
    for step in (3, 5, 1, 7):
        new = (int(number[first]) + step) % 10 or 9
        yield number[:first] + str(new) + number[first + 1:]


def change_number(text, attested):
    match = NUMBER.search(text)
    if not match:
        return None
    for value in _change_digit(match.group()):
        if value not in attested:
            return text[:match.start()] + value + text[match.end():]
    return None


def swap_number(text, attested):
    """Replace the first number with a different number that the cited passage does contain."""
    match = NUMBER.search(text)
    if not match:
        return None
    others = sorted(n for n in attested if n != match.group() and n not in NUMBER.findall(text))
    if not others:
        return None
    return text[:match.start()] + others[0] + text[match.end():]


def shift_time(text, attested):
    lowered = text.lower()
    for old, new in TIME_WORDS:
        match = re.search(rf"(?<!\w){re.escape(old)}(?!\w)", lowered)
        if match:
            return text[:match.start()] + new + text[match.end():]
    match = DATE.search(text)
    if not match:
        return None
    changed = change_number(match.group(), attested)
    return text[:match.start()] + changed + text[match.end():] if changed else None


def perturb(text, evidence, pool, rng):
    """All one-step alterations of a sentence that apply to it, as {category: altered text}."""
    attested = set(NUMBER.findall(evidence))
    variants = {"control": text, "negation": negate(text), "entity": swap_entity(text, evidence, pool, rng),
                "number": change_number(text, attested), "number_swap": swap_number(text, attested),
                "time": shift_time(text, attested)}
    return {k: v for k, v in variants.items() if v and (k == "control" or v != text)}


def run(rows, tasks, judge_model, seed=20261212, log=print):
    """Build and check the adversarial cases from the final scripts in `rows` (evaluation rows)."""
    from agentcontent.evaluation import store_for
    from agentcontent.tools.verify import judge, script_lines, static_check
    by_name = {task["name"]: task for task in tasks}
    rng = random.Random(seed)
    cases = []
    for row in rows:
        if not row.get("final_script") or row["task"] not in by_name:
            continue
        store = store_for(by_name[row["task"]])
        pool = [name for source in store.sources.values() for p in source["passages"] for name in entities(p["text"])]
        for line in script_lines(row["final_script"]):
            cited = [store.passage(pid)[1] for pid in line["sources"]]
            evidence = " ".join(p["text"] for p in cited if p)
            if not evidence:
                continue
            for category, text in perturb(line["text"], evidence, pool, rng).items():
                script = {"hook": {"text": text, "sources": line["sources"]}, "body": [], "cta": ""}
                static = bool(static_check(store, script))
                verdict = judge(judge_model, store, script) if judge_model is not None else []
                failed = any(p["part"] == "judge" for p in verdict)
                cases.append({"task": row["task"], "part": line["part"], "category": category,
                              "original": line["text"], "text": text, "sources": line["sources"],
                              "static_caught": static,
                              "judge_caught": None if failed or judge_model is None else bool(verdict)})
    log(f"  Đã kiểm tra {len(cases)} câu (gốc + biến đổi)")
    return cases


def summarize(cases):
    summary = []
    for category in CATEGORIES:
        group = [c for c in cases if c["category"] == category]
        if not group:
            continue
        judged = [c for c in group if c["judge_caught"] is not None]
        summary.append({"category": category, "cases": len(group),
                        "static": sum(c["static_caught"] for c in group), "judged": len(judged),
                        "either_observed": sum(c["static_caught"] or c["judge_caught"] is not None for c in group),
                        "judge": sum(c["judge_caught"] for c in judged),
                        "either": sum(c["static_caught"] or bool(c["judge_caught"]) for c in group)})
    return summary


def markdown(summary, judge_name):
    lines = [f"Giám khảo: {judge_name}. Mẫu số chỉ tính kết quả quan sát được. Các câu gốc và biến thể "
             "cần được kiểm tra nhãn độc lập trước khi diễn giải tỷ lệ bác bỏ.", "",
             "| Loại | Số câu | Kiểm tra tĩnh bắt | Giám khảo bắt | Hai tầng bắt |", "|---|---|---|---|---|"]
    for row in summary:
        n = row["cases"]
        lines.append(f"| {LABELS[row['category']]} | {n} | {row['static']}/{n} | "
                     f"{row['judge']}/{row['judged']} | {row['either']}/{row['either_observed']} |")
    return "\n".join(lines)
