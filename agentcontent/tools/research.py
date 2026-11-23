"""Research tools: Google Trends, web/news search and page reading."""

from urllib.parse import urlsplit

from agentcontent.harness import ToolError, ToolResult
from agentcontent.sources import SourceStore, domain
from agentcontent.text import rank, shares_keywords
from agentcontent.web import Web, WebError, bing_search, top_trends


def web_client(ctx):
    return ctx.services.setdefault("web", Web())


def source_store(ctx):
    store = ctx.services.get("sources")
    if store is None:
        store = ctx.services["sources"] = SourceStore(ctx.workspace)
    return store


def google_trends(ctx, geo="", limit=10):
    geo = (geo or getattr(getattr(ctx.profile, "content", None), "geo", "") or "VN").upper()
    try:
        trends = top_trends(web_client(ctx), geo, limit)
    except WebError as exc:
        raise ToolError(f"Không lấy được Google Trends: {exc}") from exc
    rows = [{"rank": index, "query": trend.query, "traffic": trend.traffic,
             "observed": trend.observed.isoformat() if trend.observed else None,
             "related_news": [{"title": item["title"], "url": item["url"], "source": item.get("source", "")}
                              for item in trend.related[:3] if item["url"]]}
            for index, trend in enumerate(trends, 1)]
    ctx.state["trends"] = rows
    lines = [f"Top {len(rows)} xu hướng Google Trends ({geo}):"]
    for row in rows:
        lines.append(f"{row['rank']}. {row['query']} — {row['traffic'] or '?'} lượt tìm")
        lines += [f"   • {item['title']} ({item['source'] or domain(item['url'])}) {item['url']}"
                  for item in row["related_news"]]
    return ToolResult(True, "\n".join(lines), data=rows)


def web_search(ctx, query, kind="news", days=7, limit=8):
    try:
        results = bing_search(web_client(ctx), query, kind, days if kind == "news" else 0, limit)
    except WebError as exc:
        raise ToolError(f"Tìm kiếm thất bại: {exc}") from exc
    results = [item for item in results if shares_keywords(query, item["title"] + " " + item["snippet"])]
    failed = ctx.state.get("failed_urls", {})
    ctx.state.setdefault("searches", []).append({"query": query, "kind": kind, "results": len(results)})
    if not results:
        return ToolResult(True, f"Không có kết quả phù hợp cho '{query}'. Thử từ khóa ngắn hơn, bỏ dấu ngoặc kép, "
                                "hoặc đổi kind.", data=[])
    lines = [f"Kết quả {kind} cho '{query}':"]
    for index, item in enumerate(results, 1):
        date = (item["date"] or "")[:10]
        mark = "  [đã lỗi khi đọc, bỏ qua]" if item["url"] in failed else ""
        lines.append(f"{index}. {item['title']} — {domain(item['url'])} {date}\n   {item['url']}{mark}")
        if item["snippet"]:
            lines.append(f"   {item['snippet'][:200]}")
    lines.append("Dùng fetch_url để đọc bài cần thiết.")
    return ToolResult(True, "\n".join(lines), data=results)


def fetch_url(ctx, url, focus="", max_passages=4):
    store = source_store(ctx)
    record = store.by_url(url)
    known = set(store.sources)
    failed = ctx.state.setdefault("failed_urls", {})
    if record is None and urlsplit(url).path.strip("/") == "":
        raise ToolError("Đây là trang chủ, không phải bài báo. Hãy đọc URL của một bài cụ thể lấy từ web_search.")
    if record is None and url in failed:
        raise ToolError(f"URL này đã lỗi trước đó ({failed[url]}), đừng thử lại. Chọn bài khác hoặc tìm với "
                        "từ khóa khác.")
    if record is None:
        try:
            article = web_client(ctx).article(url)
        except (WebError, ValueError) as exc:
            failed[url] = str(exc)
            raise ToolError(f"Không đọc được {url}: {exc}. Hãy thử nguồn khác.") from exc
        record = store.add(article)
    passages = record["passages"]
    texts = [p["text"] for p in passages]
    order = rank(texts, focus or record["title"], limit=max_passages,
                 lead_bonus=[i < 2 for i in range(len(texts))]) if focus else list(range(min(max_passages, len(texts))))
    lines = [f"Bài này đã đọc rồi ({record['id']}, có thể URL khác dẫn về cùng bài). Đừng đọc lại: dùng mã đoạn "
             "đã có, hoặc đọc bài của trang báo khác."] if record["id"] in known else []
    lines += [f"[{record['id']}] {record['title']}", f"Nguồn: {record['domain']} | Ngày: {record['published'] or '?'}",
             f"URL: {record['url']}", f"Có {len(passages)} đoạn; các đoạn liên quan nhất:"]
    for index in sorted(order):
        lines.append(f"({passages[index]['id']}) {passages[index]['text']}")
    lines.append("Trích dẫn bằng mã đoạn, ví dụ " + passages[order[0]]["id"] + "." if order else "")
    return ToolResult(True, "\n".join(lines), data={"source_id": record["id"], "passages": [passages[i] for i in order]})


def register(registry):
    registry.tool("google_trends", "Lấy danh sách chủ đề đang thịnh hành trên Google Trends kèm lượt tìm ước "
                  "tính và vài bài báo liên quan.", {
                      "type": "object", "properties": {
                          "geo": {"type": "string", "description": "Mã quốc gia, mặc định theo hồ sơ (VN)"},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}}})(google_trends)
    registry.tool("web_search", "Tìm kiếm tin tức (kind=news, mặc định) hoặc trang web (kind=web). Trả về tiêu "
                  "đề, nguồn, ngày và URL.", {
                      "type": "object", "required": ["query"], "properties": {
                          "query": {"type": "string", "minLength": 2, "description": "Từ khóa tiếng Việt, ngắn gọn"},
                          "kind": {"type": "string", "enum": ["news", "web"], "default": "news"},
                          "days": {"type": "integer", "minimum": 1, "maximum": 60, "default": 7,
                                   "description": "Chỉ lấy tin trong số ngày gần nhất (news)"},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 8}}})(web_search)
    registry.tool("fetch_url", "Đọc một trang báo/trang web công khai, trả về các đoạn liên quan nhất kèm mã đoạn "
                  "(ví dụ S1-P2) để trích dẫn.", {
                      "type": "object", "required": ["url"], "properties": {
                          "url": {"type": "string", "description": "URL http(s) lấy từ kết quả tìm kiếm"},
                          "focus": {"type": "string", "description": "Nội dung cần tìm trong bài"},
                          "max_passages": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4}}})(fetch_url)
