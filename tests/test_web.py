import socket
import unittest
from unittest import mock

from agentcontent import web
from agentcontent.web import (
    PublicConnection,
    Web,
    WebError,
    extract_article,
    feed_date,
    feed_items,
    public_url,
    search_volume,
)


def _fake_addrinfo(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    endpoint = (ip, 443, 0, 0) if family == socket.AF_INET6 else (ip, 443)
    return [(family, socket.SOCK_STREAM, 0, "", endpoint)]


class PublicUrlTests(unittest.TestCase):
    def test_valid_urls_strip_fragment(self):
        parts = public_url("https://vnexpress.net/tin-moi.html?a=1#phan-2")
        self.assertEqual(parts.geturl(), "https://vnexpress.net/tin-moi.html?a=1")
        self.assertEqual(public_url("http://example.com:80/a").hostname, "example.com")
        self.assertEqual(public_url("https://example.com:443/a").hostname, "example.com")

    def test_rejects_malformed_and_control_urls(self):
        bad_urls = [
            "",
            "https://example.com/" + "a" * 4100,
            "https://example.com/a b",
            "https://example.com/\r\nX-Injected: 1",
            "https://example.com\\path",
        ]
        for url in bad_urls:
            with self.subTest(url=url[:40]), self.assertRaisesRegex(WebError, "Invalid public URL"):
                public_url(url)

    def test_rejects_nonstandard_scheme_credentials_or_port(self):
        bad_urls = [
            "file:///etc/passwd",
            "ftp://example.com/file",
            "https://user:pass@example.com/",
            "https://example.com:8443/secret",
            "http://example.com:8080/admin",
            "https://example.com:80/",
        ]
        for url in bad_urls:
            with self.subTest(url=url), self.assertRaisesRegex(WebError, "standard port"):
                public_url(url)


class SsrfGuardTests(unittest.TestCase):
    def test_blocks_private_loopback_link_local_multicast_and_mapped_ipv6(self):
        blocked_ips = [
            "127.0.0.1",
            "10.0.0.5",
            "172.16.0.1",
            "192.168.1.10",
            "169.254.169.254",
            "224.0.0.1",
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:10.0.0.1",
        ]
        for ip in blocked_ips:
            conn = PublicConnection(public_url("https://news.example.com/"))
            with (
                self.subTest(ip=ip),
                mock.patch.object(socket, "getaddrinfo", return_value=_fake_addrinfo(ip)),
                self.assertRaisesRegex(WebError, "nonpublic address"),
            ):
                conn.connect()

    def test_blocks_ipv6_transition_addresses(self):
        for ip in ("2002:c000:0201::1", "2001:0000:4136:e378:8000:63bf:3fff:fdd2"):
            conn = PublicConnection(public_url("https://news.example.com/"))
            with (
                self.subTest(ip=ip),
                mock.patch.object(socket, "getaddrinfo", return_value=_fake_addrinfo(ip)),
                self.assertRaisesRegex(WebError, "IPv6 transition"),
            ):
                conn.connect()


class WebClientTests(unittest.TestCase):
    def test_allows_four_redirects_and_rejects_fifth(self):
        client = Web()
        four_hops = [
            (301, {"location": "https://example.com/hop1"}, b""),
            (302, {"location": "/hop2"}, b""),
            (307, {"location": "https://example.com/hop3"}, b""),
            (308, {"location": "https://example.com/final"}, b""),
            (200, {"content-type": "text/html"}, b"ok"),
        ]
        with mock.patch.object(web, "fetch_once", side_effect=four_hops):
            final_url, body = client.get("https://example.com/start")
        self.assertEqual(final_url, "https://example.com/final")
        self.assertEqual(body, b"ok")

        five_hops = [(302, {"location": f"https://example.com/hop{i}"}, b"") for i in range(1, 6)]
        with (
            mock.patch.object(web, "fetch_once", side_effect=five_hops),
            self.assertRaisesRegex(WebError, "Redirect limit reached"),
        ):
            client.get("https://example.com/start")

    def test_blocks_https_downgrade_and_missing_location(self):
        client = Web()
        with (
            mock.patch.object(web, "fetch_once", return_value=(302, {"location": "http://example.com/plain"}, b"")),
            self.assertRaisesRegex(WebError, "HTTPS downgrade"),
        ):
            client.get("https://example.com/secure")

        with (
            mock.patch.object(web, "fetch_once", return_value=(301, {}, b"")),
            self.assertRaisesRegex(WebError, "Redirect without Location"),
        ):
            client.get("https://example.com/noloc")

    def test_article_requires_html_and_honours_robots_txt(self):
        client = Web()
        robots_body = b"User-agent: *\nDisallow: /private/\nCrawl-delay: 2\n"

        def fake_fetch(url, limit):
            if url.endswith("/robots.txt"):
                return 200, {"content-type": "text/plain"}, robots_body
            if url.endswith("/doc.pdf"):
                return 200, {"content-type": "application/pdf"}, b"%PDF"
            return 200, {"content-type": "text/html; charset=utf-8"}, b"<html></html>"

        with (
            mock.patch.object(web, "fetch_once", side_effect=fake_fetch),
            mock.patch.object(web.time, "sleep"),
        ):
            self.assertEqual(client.allowed("https://news.example.com/public/a"), 2)
            with self.assertRaisesRegex(WebError, "Blocked by robots.txt"):
                client.allowed("https://news.example.com/private/secret")
            with self.assertRaisesRegex(WebError, "Expected HTML"):
                client.get("https://news.example.com/doc.pdf", article=True)

    def test_robots_404_allows_and_excessive_crawl_delay_is_rejected(self):
        client = Web()
        with mock.patch.object(web, "fetch_once", return_value=(404, {}, b"")):
            self.assertEqual(client.allowed("https://open.example.com/a"), 0)
            self.assertIsNone(client.robots["https://open.example.com"])

        slow_robots = b"User-agent: *\nCrawl-delay: 15\n"
        with (
            mock.patch.object(web, "fetch_once", return_value=(200, {"content-type": "text/plain"}, slow_robots)),
            self.assertRaisesRegex(WebError, "crawl delay"),
        ):
            client.allowed("https://slow.example.com/a")

    def test_article_caches_errors_without_retrying(self):
        client = Web()
        with mock.patch.object(client, "get", side_effect=WebError("HTTP 503")) as mocked_get:
            with self.assertRaisesRegex(WebError, "HTTP 503"):
                client.article("https://example.com/down")
            with self.assertRaisesRegex(WebError, "HTTP 503"):
                client.article("https://example.com/down")
            self.assertEqual(mocked_get.call_count, 1)


class ParsingAndExtractionTests(unittest.TestCase):
    def test_feed_items_rejects_doctype_entity_nul_and_invalid_xml(self):
        with self.assertRaisesRegex(WebError, "Unexpected RSS declarations"):
            feed_items(b"<!DOCTYPE rss SYSTEM 'http://evil'><rss><channel/></rss>")
        with self.assertRaisesRegex(WebError, "Unexpected RSS declarations"):
            feed_items(b"<!ENTITY xxe 'boom'><rss><channel/></rss>")
        with self.assertRaisesRegex(WebError, "Unexpected RSS declarations"):
            feed_items(b"<rss>\x00<channel/></rss>")
        with self.assertRaisesRegex(WebError, "Invalid RSS"):
            feed_items(b"<rss><unclosed></rss>")
        with self.assertRaisesRegex(WebError, "RSS channel missing"):
            feed_items(b"<rss><other/></rss>")

    def test_search_volume_and_feed_date(self):
        self.assertEqual(search_volume("20,000+"), 20000.0)
        self.assertEqual(search_volume("50K+"), 50000.0)
        self.assertEqual(search_volume("1.5M+"), 1_500_000.0)
        self.assertEqual(search_volume("2B"), 2_000_000_000.0)
        self.assertEqual(search_volume("không rõ"), -1)
        self.assertIsNone(feed_date("not-a-date"))
        self.assertIsNone(feed_date("Mon, 23 Nov 2026 08:00:00"))  # missing timezone

    def test_extract_article_rejects_paywall_short_body_and_bad_image_url(self):
        blocked_html = b"<html><head><title>Just a moment...</title></head><body><p>Checking</p></body></html>"
        with self.assertRaisesRegex(WebError, "Article access restricted"):
            extract_article("https://example.com/cf", blocked_html)

        paywall_html = b"<html><body><h1>Tin</h1><div class='paywall'>Mua goi</div></body></html>"
        with self.assertRaisesRegex(WebError, "Article access restricted"):
            extract_article("https://example.com/pay", paywall_html)

        short_html = b"<html><body><h1>Tin ngan</h1><article><p>Qua ngan.</p></article></body></html>"
        with self.assertRaisesRegex(WebError, "Article body too short"):
            extract_article("https://example.com/short", short_html)

        bad_img_html = (
            "<html><head><meta property='og:image' content='javascript:alert(1)'></head><body>"
            "<h1>Bản tin thời tiết</h1><article>"
            "<p>Không khí lạnh tăng cường mạnh xuống miền Bắc từ đêm nay làm nhiệt độ giảm sâu tại nhiều tỉnh vùng núi.</p>"
            "<p>Cơ quan khí tượng cảnh báo mưa rào rải rác kèm gió giật mạnh tại khu vực ven biển vịnh Bắc Bộ trong hai ngày tới.</p>"
            "<p>Người dân được khuyến cáo chủ động giữ ấm và theo dõi các bản tin dự báo tiếp theo từ đài khí tượng địa phương.</p>"
            "</article></body></html>"
        ).encode("utf-8")
        parsed = extract_article("https://example.com/weather", bad_img_html)
        self.assertIsNone(parsed["image"])
        self.assertEqual(len(parsed["paragraphs"]), 3)


if __name__ == "__main__":
    unittest.main()
