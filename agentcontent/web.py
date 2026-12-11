"""Safe public web access: Google Trends RSS, Bing search RSS and article extraction.

Every request resolves the host and refuses private/loopback addresses, follows at most four
redirects (five requests) without HTTPS downgrade, caps response size and time, and honours robots.txt for pages.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from gzip import GzipFile
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import ipaddress
import re
import socket
import ssl
import time
import unicodedata
from urllib.parse import parse_qs, quote, urljoin, urlencode, urlsplit
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET
from zlib import error as ZlibError

from bs4 import BeautifulSoup


TRENDS_NAMESPACE = "{https://trends.google.com/trending/rss}"
USER_AGENT = "AgentContentVietnamese/1.0"
MAX_PAGE_BYTES = 3_000_000
REDIRECTS = {301, 302, 303, 307, 308}
TLS = ssl.create_default_context()


class WebError(RuntimeError):
    pass


class PublicConnection(HTTPConnection):
    """Connect to a validated numeric address while preserving HTTP Host and TLS SNI."""

    def __init__(self, url):
        super().__init__(url.hostname, 443 if url.scheme == "https" else 80, timeout=8)
        self.secure = url.scheme == "https"

    def connect(self):
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        for entry in addresses:
            address = ipaddress.ip_address(entry[4][0])
            if isinstance(address, ipaddress.IPv6Address):
                if address.sixtofour or address.teredo:
                    raise WebError("Unsupported IPv6 transition address")
                address = address.ipv4_mapped or address
            if not address.is_global or address.is_multicast:
                raise WebError("URL resolves to a nonpublic address")
        last_error = None
        for family, kind, protocol, _, endpoint in addresses[:3]:
            sock = socket.socket(family, kind, protocol)
            try:
                sock.settimeout(self.timeout)
                sock.connect(endpoint)
                self.sock = TLS.wrap_socket(sock, server_hostname=self.host) if self.secure else sock
                return
            except OSError as exc:
                sock.close()
                last_error = exc
        raise WebError(f"Connection failed: {last_error}")


def public_url(url):
    if not url or len(url) > 4096 or any(c.isspace() or ord(c) <= 32 or c in "\\\x7f" for c in url):
        raise WebError("Invalid public URL")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443 if parts.scheme == "https" else 80)):
        raise WebError("Expected public HTTP(S) URL with a standard port")
    return parts._replace(fragment="")


def fetch_once(url, byte_limit):
    parts = public_url(url)
    connection = PublicConnection(parts)
    try:
        target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parts.query:
            target += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
        connection.request("GET", target, headers={
            "User-Agent": USER_AGENT, "Accept-Encoding": "gzip, identity", "Connection": "close",
        })
        with connection.getresponse() as response:
            headers = dict((key.lower(), value) for key, value in response.getheaders())
            body = b""
            if response.status == 200:
                encoding = headers.get("content-encoding", "identity").lower()
                if encoding not in {"identity", "gzip"}:
                    raise WebError("Unexpected content encoding")
                chunks, size = [], 0
                deadline = time.monotonic() + 12
                while chunk := response.read1(min(65536, byte_limit + 1 - size)):
                    size += len(chunk)
                    if size > byte_limit or time.monotonic() > deadline:
                        raise WebError("Response exceeds size or time budget")
                    chunks.append(chunk)
                body = b"".join(chunks)
                if encoding == "gzip":
                    with GzipFile(fileobj=BytesIO(body)) as archive:
                        body = archive.read(byte_limit + 1)
                    if len(body) > byte_limit:
                        raise WebError("Decompressed response exceeds size limit")
            return response.status, headers, body
    except (OSError, EOFError, HTTPException, UnicodeError, ZlibError) as exc:
        raise WebError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        connection.close()


class Web:
    def __init__(self):
        self.robots = {}
        self.pages = {}
        self.last_fetch = {}

    def allowed(self, url):
        parts = public_url(url)
        origin = f"{parts.scheme}://{parts.netloc.lower()}"
        if origin not in self.robots:
            try:
                _, body = self.get(origin + "/robots.txt", limit=256_000)
            except WebError as exc:
                if str(exc) in {"HTTP 404", "HTTP 410"}:
                    self.robots[origin] = None
                else:
                    raise
            else:
                policy = RobotFileParser()
                policy.parse(body.decode("utf-8-sig", errors="replace").splitlines())
                self.robots[origin] = policy
        policy = self.robots[origin]
        if policy is None:
            return 0
        if not policy.can_fetch(USER_AGENT, url):
            raise WebError("Blocked by robots.txt")
        rate = policy.request_rate(USER_AGENT)
        delay = max(policy.crawl_delay(USER_AGENT) or 0, rate.seconds / rate.requests if rate and rate.requests else 0)
        if delay > 8:
            raise WebError("robots.txt crawl delay exceeds run budget")
        return delay

    def get(self, url, *, article=False, limit=MAX_PAGE_BYTES):
        for _ in range(5):
            target = public_url(url)
            url = target.geturl()
            if article:
                host = target.hostname
                delay = max(1, self.allowed(url))
                time.sleep(max(0, self.last_fetch.get(host, 0) + delay - time.monotonic()))
                self.last_fetch[host] = time.monotonic()
            status, headers, body = fetch_once(url, limit)
            if status in REDIRECTS:
                location = headers.get("location")
                if not location:
                    raise WebError("Redirect without Location")
                old_scheme = target.scheme
                target = public_url(urljoin(url, location))
                if old_scheme == "https" and target.scheme != "https":
                    raise WebError("HTTPS downgrade")
                url = target.geturl()
                continue
            if status != 200:
                raise WebError(f"HTTP {status}")
            if article and headers.get("content-type", "").split(";")[0].strip().lower() not in {
                "text/html", "application/xhtml+xml",
            }:
                raise WebError("Expected HTML")
            return url, body
        raise WebError("Redirect limit reached")

    def article(self, url):
        if url not in self.pages:
            try:
                final, body = self.get(url, article=True)
                self.pages[url] = extract_article(final, body)
            except (WebError, ValueError, RecursionError) as exc:
                self.pages[url] = WebError(str(exc))
        result = self.pages[url]
        if isinstance(result, WebError):
            raise result
        return result


def clean(value):
    return " ".join(unicodedata.normalize("NFC", value or "").split())


def feed_date(value):
    try:
        date = parsedate_to_datetime(value)
        return date.astimezone(timezone.utc) if date.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def feed_items(body):
    if b"\0" in body or re.search(br"<!\s*(DOCTYPE|ENTITY)\b", body, re.I):
        raise WebError("Unexpected RSS declarations")
    try:
        channel = ET.fromstring(body).find("channel")
    except ET.ParseError as exc:
        raise WebError("Invalid RSS") from exc
    if channel is None:
        raise WebError("RSS channel missing")
    return channel.findall("item")


def search_volume(text):
    match = re.fullmatch(r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*([KMB]?)\+?", text, re.I)
    if not match:
        return -1
    multiplier = {"": 1, "K": 1000, "M": 1_000_000, "B": 1_000_000_000}
    return float(match[1].replace(",", "")) * multiplier[match[2].upper()]


@dataclass
class Trend:
    query: str
    traffic: str
    observed: datetime | None
    related: list


def top_trends(web, geo="VN", limit=10):
    """Google Trends daily RSS, sorted by approximate search volume (feed order on ties)."""
    _, body = web.get("https://trends.google.com/trending/rss?" + urlencode({"geo": geo}))
    trends = {}
    for item in feed_items(body):
        query = clean(item.findtext("title"))
        if not query:
            continue
        traffic = clean(item.findtext(TRENDS_NAMESPACE + "approx_traffic"))
        observed = feed_date(item.findtext("pubDate"))
        related = [
            {"url": clean(node.findtext(TRENDS_NAMESPACE + "news_item_url")),
             "title": clean(node.findtext(TRENDS_NAMESPACE + "news_item_title")),
             "source": clean(node.findtext(TRENDS_NAMESPACE + "news_item_source"))}
            for node in item.findall(TRENDS_NAMESPACE + "news_item")
        ]
        trends.setdefault(query.casefold(), Trend(query, traffic, observed, related))
    if not trends:
        raise WebError("Google Trends feed contains no topics")
    return sorted(trends.values(), key=lambda trend: search_volume(trend.traffic), reverse=True)[:limit]


def _result_url(link):
    parts = public_url(link)
    if parts.hostname == "www.bing.com" and parts.path == "/news/apiclick.aspx":
        link = parse_qs(parts.query).get("url", [""])[0]
    return public_url(link).geturl()


def bing_search(web, query, kind="news", days=7, limit=8):
    """Bing News or Bing Web search via their RSS output. kind: news | web."""
    params = {"q": query, "format": "rss", "setlang": "vi", "mkt": "vi-VN", "cc": "VN"}
    path = "/news/search?" if kind == "news" else "/search?"
    _, body = web.get("https://www.bing.com" + path + urlencode(params), limit=800_000)
    now = datetime.now(timezone.utc)
    earliest = now - timedelta(days=days) if days else None
    results = []
    for item in feed_items(body):
        date = feed_date(item.findtext("pubDate"))
        if kind == "news" and earliest and (date is None or not earliest <= date <= now + timedelta(hours=6)):
            continue
        try:
            url = _result_url(clean(item.findtext("link")))
        except (WebError, ValueError):
            continue
        results.append({"url": url, "title": clean(item.findtext("title")),
                        "snippet": clean(BeautifulSoup(item.findtext("description") or "", "html.parser").get_text(" "))[:300],
                        "date": date.isoformat() if date else None})
        if len(results) >= limit:
            break
    return results


ARTICLE_SELECTOR = (
    '[itemprop="articleBody"], .fck_detail, .detail__content, .detail-content, .detail-content-body, '
    '.article-body, .article-content, .cms-body, .content-detail, .post-detail-body, '
    '.singular-content, #postContent, [data-role="content"], article'
)


def _paragraphs(block):
    return list(dict.fromkeys(
        value for p in block.find_all(["p", "li"])
        if len(value := clean(p.get_text(" ", strip=True))) >= 55
        and sum(len(a.get_text(strip=True)) for a in p.find_all("a")) < len(value) * 0.8
    ))


def extract_article(url, body):
    """Main text of a news article or, failing that, of a generic page."""
    soup = BeautifulSoup(body, "html.parser")
    title = soup.select_one("h1") or soup.title
    published = soup.select_one('meta[property="article:published_time"], meta[itemprop="datePublished"]')
    image = soup.select_one('meta[property="og:image"]')
    description = soup.select_one('meta[name="description"], meta[property="og:description"]')
    for node in soup.find_all(["script", "style", "aside", "nav", "footer", "noscript", "form"]):
        node.decompose()
    for node in soup.select(
        ".sidebar, .related-news, .box-tin-lien-quan, .content-bv-lq, .relate-news-demo, [hidden]"
    ):
        node.decompose()
    page_title = clean(title.get_text(" ", strip=True)) if title else ""
    if (re.search(r"access denied|just a moment|captcha|đăng nhập", page_title, re.I)
            or soup.select_one(".paywall, .subscription-wall, #cf-challenge-running")):
        raise WebError("Article access restricted")
    paragraphs = []
    for block in soup.select(ARTICLE_SELECTOR) or [soup.select_one("main") or soup.body or soup]:
        candidate = _paragraphs(block)
        if sum(map(len, candidate)) > sum(map(len, paragraphs)):
            paragraphs = candidate
    if len(paragraphs) < 2 or sum(map(len, paragraphs)) < 300:
        raise WebError("Article body too short")
    image_url = None
    if image and image.get("content"):
        try:
            image_url = public_url(urljoin(url, image["content"])).geturl()
        except WebError:
            image_url = None
    return {"url": url, "title": page_title, "published": published.get("content") if published else None,
            "description": clean(description.get("content")) if description else "",
            "image": image_url, "paragraphs": paragraphs[:60]}
