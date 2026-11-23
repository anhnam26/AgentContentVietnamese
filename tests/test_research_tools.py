import tempfile
import unittest

from agentcontent.harness import ToolContext, ToolError, Workspace
from agentcontent.tools import build_registry
from agentcontent.tools.research import fetch_url, google_trends, web_search
from agentcontent.web import WebError, extract_article
from agentcontent.text import chunk, overlap, rank, shares_keywords, tokens

TRENDS_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
<item><title>bão số 3</title><ht:approx_traffic>20,000+</ht:approx_traffic>
<pubDate>Mon, 23 Nov 2026 08:00:00 +0700</pubDate>
<ht:news_item><ht:news_item_title>Bão số 3 đổ bộ</ht:news_item_title>
<ht:news_item_url>https://vnexpress.net/bao-so-3.html</ht:news_item_url><ht:news_item_source>VnExpress</ht:news_item_source></ht:news_item>
</item>
<item><title>giá vàng</title><ht:approx_traffic>50K+</ht:approx_traffic><pubDate>Mon, 23 Nov 2026 07:00:00 +0700</pubDate></item>
</channel></rss>""".encode()

SEARCH_RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Giá vàng tăng mạnh</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2ftuoitre.vn%2fgia-vang.htm</link>
<description>Giá vàng &lt;b&gt;tăng&lt;/b&gt; 2 triệu</description><pubDate>{date}</pubDate></item>
</channel></rss>"""

ARTICLE_HTML = """<html><head><title>Bão số 3</title><meta property="og:image" content="/img/a.jpg"></head><body>
<h1>Bão số 3 đổ bộ vào Quảng Ninh</h1><article class="fck_detail">
<p>Bão số 3 đổ bộ vào Quảng Ninh lúc 10h sáng nay với sức gió mạnh cấp 12, giật cấp 14 theo cơ quan khí tượng.</p>
<p>Hơn 50.000 người dân ven biển đã được sơ tán đến nơi an toàn trước khi bão vào bờ theo báo cáo của tỉnh.</p>
<p>Các chuyến bay đến sân bay Vân Đồn bị hủy trong ngày, nhiều tàu thuyền đã vào nơi tránh trú an toàn.</p>
</article></body></html>""".encode()


class FakeWeb:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append(url)
        for prefix, body in self.pages.items():
            if url.startswith(prefix):
                return url, body
        raise WebError("HTTP 404")

    def article(self, url):
        _, body = self.get(url)
        return extract_article(url, body)


class TextTests(unittest.TestCase):
    def test_tokens_fold_accents(self):
        self.assertEqual(tokens("Đà Nẵng mưa lớn"), ["da", "nang", "mua", "lon"])

    def test_shares_keywords_needs_more_than_one_common_word(self):
        query = "giai dua ghe ngo can tho 2026 so luong van dong vien"
        self.assertTrue(shares_keywords(query, "Hơn 6.900 vận động viên tham gia giải Đua ghe Ngo năm 2026 ở Cần Thơ"))
        self.assertFalse(shares_keywords(query, "Giải bài tập Toán đầy đủ số học, đại số"))
        self.assertTrue(shares_keywords("bão", "Bão số 3 đổ bộ"))

    def test_chunk_and_rank(self):
        passages = list(chunk(["Câu một nói về bóng đá. Câu hai cũng vậy.", "Giá vàng hôm nay tăng mạnh."], size=40))
        self.assertGreaterEqual(len(passages), 2)
        best = rank(passages, "giá vàng")[0]
        self.assertIn("vàng", passages[best])
        self.assertGreater(overlap("giá vàng tăng", "Giá vàng hôm nay tăng mạnh"), 0.9)


class ResearchToolTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from email.utils import format_datetime
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        date = format_datetime(datetime.now(timezone.utc))
        self.web = FakeWeb({
            "https://trends.google.com/": TRENDS_RSS,
            "https://www.bing.com/news/search": SEARCH_RSS.format(date=date).encode(),
            "https://vnexpress.net/bao-so-3.html": ARTICLE_HTML,
        })
        self.ctx = ToolContext(workspace=Workspace(self.tmp.name, "r"), services={"web": self.web})

    def test_registry_has_research_tools(self):
        self.assertTrue({"google_trends", "web_search", "fetch_url"} <= set(build_registry().names()))

    def test_google_trends_sorted_by_volume(self):
        result = google_trends(self.ctx, geo="vn", limit=5)
        self.assertEqual([row["query"] for row in result.data], ["giá vàng", "bão số 3"])
        self.assertIn("geo=VN", self.web.requests[0])
        self.assertIn("Bão số 3 đổ bộ", result.content)

    def test_web_search_unwraps_bing_links(self):
        result = web_search(self.ctx, "giá vàng")
        self.assertEqual(result.data[0]["url"], "https://tuoitre.vn/gia-vang.htm")
        self.assertIn("tăng 2 triệu", result.data[0]["snippet"])

    def test_fetch_url_registers_source_with_passage_ids(self):
        result = fetch_url(self.ctx, "https://vnexpress.net/bao-so-3.html", focus="sơ tán")
        self.assertIn("[S1]", result.content)
        self.assertIn("S1-P1", result.content)
        store = self.ctx.services["sources"]
        self.assertEqual(store.all()[0]["image"], "https://vnexpress.net/img/a.jpg")
        self.assertTrue(self.ctx.workspace.exists("sources.json"))
        again = fetch_url(self.ctx, "https://vnexpress.net/bao-so-3.html")
        self.assertEqual(again.data["source_id"], "S1")
        self.assertIn("đã đọc rồi", again.content)
        self.assertNotIn("đã đọc rồi", result.content)

    def test_fetch_failure_is_tool_error(self):
        with self.assertRaises(ToolError):
            fetch_url(self.ctx, "https://example.com/missing")

    def test_failed_url_is_not_fetched_again_and_is_flagged_in_search(self):
        url = "https://tuoitre.vn/gia-vang.htm"
        with self.assertRaises(ToolError):
            fetch_url(self.ctx, url)
        requests = len(self.web.requests)
        with self.assertRaisesRegex(ToolError, "đừng thử lại"):
            fetch_url(self.ctx, url)
        self.assertEqual(len(self.web.requests), requests)
        self.assertIn("[đã lỗi khi đọc", web_search(self.ctx, "giá vàng").content)

    def test_search_drops_results_without_query_keywords(self):
        self.assertEqual(web_search(self.ctx, "bóng đá").data, [])


class ClaimCheckTests(unittest.TestCase):
    def setUp(self):
        from agentcontent.sources import SourceStore
        self.store = SourceStore()
        self.store.add({"url": "https://a.vn/x", "title": "Giải đua ghe Ngo Cần Thơ 2026", "published": "2026-11-23",
                        "paragraphs": ["Giải đua ghe Ngo khai mạc trưa nay trên sông Maspéro với nhiều đội tham gia.",
                                       "x " * 400, "Năm nay có 84 đội ghe tham gia tranh tài trên sông Maspéro."]})

    def test_numbers_from_headline_and_year_are_attested(self):
        from agentcontent.tools.notes import check_claim
        _, problems = check_claim(self.store, "Giải đua ghe Ngo 2026 khai mạc trưa nay trên sông Maspéro.", ["S1-P1"])
        self.assertEqual(problems, [])

    def test_missing_number_points_to_passage_that_has_it(self):
        from agentcontent.tools.notes import check_claim
        pid = self.store.passages_with("84", ["S1"])[0]
        _, problems = check_claim(self.store, "Giải đua ghe Ngo có 84 đội tham gia trên sông Maspéro.", ["S1-P1"])
        self.assertIn(pid, problems[0])
        _, problems = check_claim(self.store, "Giải đua ghe Ngo có 99 đội tham gia trên sông Maspéro.", ["S1-P1"])
        self.assertIn("hãy bỏ số đó", problems[0])


if __name__ == "__main__":
    unittest.main()
