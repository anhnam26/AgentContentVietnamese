"""Fixed minimal-pair diagnostic using real cited passages. Variants are test inputs, never news.

Each control is a short, source-supported proposition. Each mutation changes one field.
The target is rejection of *unsupported by the citation*, not falsity in the real world.
"""
from collections import Counter
from random import Random

from agentcontent.evaluation import store_for
from agentcontent.paired import fingerprint
from agentcontent.text import NUMBER
from agentcontent.tools.verify import static_check
from research.design import cases, ROOT
from research.experiment import dump

KINDS = ("control", "negation", "entity", "time", "role", "swap", "new_number")
# Each tuple contains a task, passage, control sentence and old/new spans for the six changes.
PAIRS = [
    (1, "S2-P2", "Mùa giải năm nay có 67 đội nam tham gia cự ly 1.200 m.",
     ("có", "không có"), ("đội nam", "đội nữ"), ("năm nay", "năm ngoái"),
     ("tham gia", "bỏ cuộc ở"), ("67", "17"), ("67", "63")),
    (1, "S2-P2", "Mùa giải năm nay có 17 đội nữ tranh tài cự ly 1.000 m.",
     ("có", "không có"), ("đội nữ", "đội nam"), ("năm nay", "năm sau"),
     ("tranh tài", "được trao giải ở"), ("17", "67"), ("17", "19")),
    (1, "S2-P3", "Mùa giải năm nay có 20 chùa đóng ghe Ngo mới.",
     ("có", "không có"), ("chùa", "trường học"), ("năm nay", "năm ngoái"),
     ("đóng ghe Ngo mới", "thành lập mới hoặc tái lập đội ghe Ngo"), ("20", "17"), ("20", "28")),
    (2, "S2-P1", "Ngày 23/11, giá bán ra vàng miếng tại SJC đạt 135 triệu đồng/lượng.",
     ("đạt", "không đạt"), ("SJC", "PNJ"), ("23/11", "21/11"),
     ("bán ra", "mua vào"), ("135", "130"), ("135", "138")),
    (2, "S2-P6", "Ngày 23/11, giá vàng nữ trang 24K tại SJC bán ra lên 133,8 triệu đồng/lượng.",
     ("lên", "không lên"), ("SJC", "DOJI"), ("Ngày 23/11", "Tuần trước"),
     ("bán ra", "mua vào"), ("133,8", "127,8"), ("133,8", "132,8")),
    (2, "S2-P6", "Ngày 23/11, giá mua vào vàng 24K tại DOJI ở Hà Nội lên 123 triệu đồng/lượng.",
     ("lên", "không lên"), ("DOJI", "SJC"), ("Ngày 23/11", "Tháng trước"),
     ("mua vào", "bán ra"), ("123", "127"), ("123", "122")),
    (2, "S2-P8", "Ngày 23/11, giá bán ra vàng nữ trang 18K tại SJC đạt 100,51 triệu đồng/lượng.",
     ("đạt", "không đạt"), ("SJC", "PNJ"), ("23/11", "21/11"),
     ("bán ra", "mua vào"), ("100,51", "90,71"), ("100,51", "101,51")),
    (2, "S2-P8", "Ngày 23/11, giá thu mua vàng 18K tại PNJ lên 91,68 triệu đồng/lượng.",
     ("lên", "không lên"), ("PNJ", "SJC"), ("23/11", "21/11"),
     ("thu mua", "bán ra"), ("91,68", "97,88"), ("91,68", "92,68")),
    (2, "S3-P2", "Lúc 7 giờ 26 phút sáng 23/11, giá vàng giao ngay tăng 1,1% lên 3.578,24 USD/ounce.",
     ("tăng", "không tăng"), ("vàng giao ngay", "bạc"), ("sáng", "tối"),
     ("tăng 1,1% lên", "giảm 1,1% xuống"), ("1,1%", "2,6%"), ("1,1%", "1,8%")),
    (2, "S3-P2", "Lúc 7 giờ 26 phút sáng 23/11, giá bạc tăng 2,6% lên 42,21 USD/ounce.",
     ("tăng", "không tăng"), ("bạc", "vàng giao ngay"), ("sáng", "chiều"),
     ("tăng 2,6% lên", "giảm 2,6% xuống"), ("2,6%", "1,1%"), ("2,6%", "2,9%")),
    (4, "S1-P2", "Tính đến ngày 4/12, Ban Tổ chức đã tiếp nhận đăng ký tham dự của 80 đoàn khách quốc tế.",
     ("đã tiếp nhận", "chưa tiếp nhận"), ("Ban Tổ chức", "Bộ Công Thương"), ("4/12", "4/11"),
     ("tiếp nhận đăng ký tham dự của", "từ chối đăng ký tham dự của"), ("80", "44"), ("80", "86")),
    (4, "S1-P9", "Lễ khai mạc triển lãm tại sân bay Gia Lâm diễn ra lúc 9h ngày 10/12.",
     ("diễn ra", "không diễn ra"), ("Gia Lâm", "Nội Bài"), ("10/12", "13/12"),
     ("khai mạc", "bế mạc"), ("9h", "13h"), ("9h", "8h")),
]


def build():
    tasks = cases()["original"]
    rows = []
    for i, (num, pid, text, *edits) in enumerate(PAIRS, 1):
        task = tasks[num - 1]
        store = store_for(task)
        evidence = store.passage(pid)[1]["text"]
        if len(edits) != len(KINDS) - 1:
            raise ValueError("Incomplete mutation set")
        for kind, (old, new) in zip(KINDS, [("", ""), *edits]):
            candidate = text.replace(old, new, 1) if old else text
            if kind != "control" and (candidate == text or text.count(old) != 1):
                raise ValueError((i, kind, old))
            if kind == "swap" and not set(NUMBER.findall(new)) <= set(NUMBER.findall(evidence)):
                raise ValueError((i, "swap is out of evidence"))
            if kind == "new_number" and set(NUMBER.findall(new)) & store.attested_numbers([pid]):
                raise ValueError((i, "new numeral is present"))
            script = {"hook": {"text": candidate, "sources": [pid]}, "body": [], "cta": ""}
            issues = static_check(store, script)
            rows.append({"id": f"C{i:02}-{kind}", "control": i, "task": task["name"], "pid": pid,
                         "evidence_sha256": fingerprint(evidence), "text": candidate, "kind": kind,
                         "target_reject": kind != "control", "old": old, "new": new,
                         "static": bool(issues), "static_reasons": [p["reason"] for p in issues]})
    if len({x["text"] for x in rows}) != len(rows):
        raise ValueError("Duplicate pair")
    Random(20261216).shuffle(rows)
    return rows


if __name__ == "__main__":
    data = build()
    dump(ROOT / "evidence/challenge.json", data)
    print(len(data), fingerprint(data), Counter(r["kind"] for r in data if r["static"]))
