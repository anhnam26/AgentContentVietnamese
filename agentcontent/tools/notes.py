"""Evidence notebook: the agent records claims it found, each tied to the passage ids that support it."""

from agentcontent.harness import ToolError, ToolResult
from agentcontent.text import NUMBER, overlap
from agentcontent.tools.research import source_store

MIN_OVERLAP = 0.35
NOTES_FILE = "notes.json"


def load_notes(ctx):
    notes = ctx.state.get("notes")
    if notes is None:
        notes = ctx.state["notes"] = ctx.workspace.read_json(NOTES_FILE, []) if ctx.workspace else []
    return notes


def check_claim(store, claim, passage_ids):
    """Return (passages, problems). A claim must share wording and every number with its passages."""
    passages, problems = [], []
    for passage_id in passage_ids:
        _, passage = store.passage(passage_id)
        if passage is None:
            problems.append(f"không có đoạn {passage_id}; chỉ dùng mã đoạn hiện trong kết quả fetch_url")
        else:
            passages.append(passage)
    if not passages:
        return passages, problems or ["cần ít nhất một mã đoạn nguồn"]
    joined = " ".join(p["text"] for p in passages)
    missing = sorted(set(NUMBER.findall(claim)) - store.attested_numbers(passage_ids))
    if missing:
        sources = sorted({pid.split("-", 1)[0] for pid in passage_ids})
        found = sorted({pid for n in missing for pid in store.passages_with(n, sources)} - set(passage_ids))
        hint = (f"; các đoạn có số này: {', '.join(found)} (thêm vào passage_ids)" if found
                else "; hãy bỏ số đó khỏi ghi chú (kể cả năm trong tên sự kiện) hoặc dẫn đúng đoạn chứa nó")
        problems.append(f"số liệu {missing} không có trong đoạn nguồn{hint}")
    if overlap(claim, joined) < MIN_OVERLAP:
        problems.append("nội dung không khớp với đoạn nguồn; hãy diễn đạt sát nguồn hơn")
    return passages, problems


def save_note(ctx, claim, passage_ids, kind="fact"):
    store = source_store(ctx)
    _, problems = check_claim(store, claim, passage_ids)
    if problems:
        rejected = ctx.state.setdefault("rejected_claims", set())
        key = (claim.strip().casefold(), tuple(passage_ids))
        repeat = " Ghi chú này đã bị từ chối y hệt trước đó: viết lại khác đi hoặc chuyển sang dữ kiện khác." \
            if key in rejected else ""
        rejected.add(key)
        raise ToolError("Chưa lưu ghi chú: " + "; ".join(problems) + "." + repeat)
    notes = load_notes(ctx)
    key = claim.strip().casefold()
    if any(note["claim"].casefold() == key for note in notes):
        return ToolResult(True, "Ghi chú này đã có.")
    note = {"id": f"N{len(notes) + 1}", "claim": claim.strip(), "passage_ids": passage_ids, "kind": kind}
    notes.append(note)
    if ctx.workspace:
        ctx.workspace.write_json(NOTES_FILE, notes)
    sources = {pid.split("-", 1)[0] for n in notes for pid in n["passage_ids"]}
    return ToolResult(True, f"Đã lưu {note['id']}. Tổng {len(notes)} ghi chú từ {len(sources)} nguồn.", data=note)


def read_notes(ctx):
    notes = load_notes(ctx)
    if not notes:
        return ToolResult(True, "Chưa có ghi chú nào.", data=[])
    store = source_store(ctx)
    lines = []
    for note in notes:
        source, _ = store.passage(note["passage_ids"][0])
        origin = f"{source['domain']}" if source else "?"
        lines.append(f"{note['id']} [{note['kind']}] {note['claim']} (nguồn {', '.join(note['passage_ids'])} · {origin})")
    return ToolResult(True, "\n".join(lines), data=notes)


def register(registry):
    registry.tool("save_note", "Lưu một dữ kiện tìm được vào sổ ghi chú, kèm mã đoạn nguồn hỗ trợ (ví dụ "
                  "[\"S1-P2\"]). Dữ kiện phải diễn đạt sát nguồn, giữ đúng số liệu.", {
                      "type": "object", "required": ["claim", "passage_ids"], "properties": {
                          "claim": {"type": "string", "minLength": 10, "maxLength": 400},
                          "passage_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3},
                          "kind": {"type": "string", "enum": ["fact", "number", "quote", "opinion", "forecast"],
                                   "default": "fact"}}}, side_effect="write")(save_note)
    registry.tool("read_notes", "Xem lại toàn bộ ghi chú đã lưu.")(read_notes)
