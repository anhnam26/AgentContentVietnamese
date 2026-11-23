"""search_archive: look up background in the local news corpus. Results join the run's source store,
so notes and scripts can cite archive passages (A-sources) exactly like web pages."""

from agentcontent.archive import Archive, ArchiveError
from agentcontent.harness import ToolError, ToolResult
from agentcontent.text import rank, shares_keywords
from agentcontent.tools.research import source_store


def archive_client(ctx):
    archive = ctx.services.get("archive")
    if archive is None:
        try:
            archive = ctx.services["archive"] = Archive(ctx.config.paths.resolve("archive_db"))
        except (ArchiveError, AttributeError) as exc:
            raise ToolError(f"Kho lưu trữ chưa sẵn sàng: {exc}") from exc
    return archive


def search_archive(ctx, query, limit=4):
    try:
        hits = archive_client(ctx).search(query, limit * 5)
    except ArchiveError as exc:
        raise ToolError(str(exc)) from exc
    # Long articles contain almost any set of words; only keep those whose headline is about the query.
    hits = [hit for hit in hits if shares_keywords(query, hit["title"])][:limit]
    if not hits:
        return ToolResult(True, f"Kho lưu trữ không có bài nào khớp '{query}'.", data=[])
    store = source_store(ctx)
    lines = [f"Kho báo cũ (bối cảnh, không phải tin mới; không có ngày đăng) cho '{query}':"]
    found = []
    for hit in hits:
        record = store.add({"url": f"archive:{hit['id'][:16]}", "title": hit["title"],
                            "paragraphs": [hit["title"], *hit["text"].split("\n")]},
                           origin=f"archive:{hit['source'] or 'local'}")
        passages = record["passages"]
        best = rank([p["text"] for p in passages], query, limit=2)
        lines.append(f"[{record['id']}] {hit['title']} — {hit['source']}/{hit['category']}")
        lines += [f"  ({passages[i]['id']}) {passages[i]['text']}" for i in sorted(best)]
        found.append({"source_id": record["id"], "title": hit["title"], "passages": [passages[i] for i in best]})
    lines.append("Chỉ dùng cho bối cảnh/lịch sử. Tin mới phải lấy từ web_search và fetch_url.")
    return ToolResult(True, "\n".join(lines), data=found)


def register(registry):
    registry.tool("search_archive", "Tra kho báo tiếng Việt đã lưu sẵn trên máy (bài cũ, không có ngày) để lấy "
                  "bối cảnh, lịch sử, định nghĩa. Trả về đoạn kèm mã để trích dẫn.", {
                      "type": "object", "required": ["query"], "properties": {
                          "query": {"type": "string", "minLength": 2, "description": "Từ khóa tiếng Việt"},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4}}})(search_archive)
