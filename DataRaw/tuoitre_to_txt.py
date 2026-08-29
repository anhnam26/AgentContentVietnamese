"""Thu thập bài Tuổi Trẻ theo mục lớn/mục con và lưu thành TXT."""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter

try:
    import msvcrt
except ImportError:  # pragma: no cover - chỉ dùng trên Windows.
    msvcrt = None

try:
    import fcntl
except ImportError:  # pragma: no cover - chỉ dùng trên Unix.
    fcntl = None


BASE_URL = "https://tuoitre.vn/"
MAIN_HOSTS = {"tuoitre.vn", "www.tuoitre.vn"}
JOB_HOST = "vieclam.tuoitre.vn"
OFFICIAL_HOSTS = MAIN_HOSTS | {JOB_HOST}
MAX_HTML_SIZE = 20 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
RECOVERY_REQUEST_SPACING = 0.05
STATUS_UPDATE_INTERVAL = 0.25
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo Tuổi Trẻ"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 TuoiTreTextCollector/1.0"
)

ARTICLE_CONTAINER_SELECTORS = (
    ".main-content-body > .content.main-detail-body",
    "[data-role='content'].detail-content",
    ".detail-content.afcbc-body",
    ".detail-content.contentOuter",
    "[data-role='content']",
    ".content-detail",
    ".entry-content",
    ".article-content",
)

MEDIA_SELECTORS = (
    "figure",
    "figcaption",
    "picture",
    "img",
    "video",
    "audio",
    "source",
    "iframe",
    ".PhotoCMS_Caption",
    ".PhotoCMS_Author",
    ".VideoCMS_Caption",
    ".image-caption",
    ".caption",
    ".photo",
    ".gallery",
    ".slideshow",
    ".desc_image",
    ".slide_content",
    ".VCSortableInPreviewMode[type='Photo' i]",
    ".VCSortableInPreviewMode[type='PhotoInContentBox' i]",
    ".VCSortableInPreviewMode[type='Video' i]",
    ".VCSortableInPreviewMode[type='VideoStream' i]",
    "[data-type='photo']",
    "[data-type='video']",
)

NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "form",
    "button",
    ".detail__related",
    ".related-news",
    ".kbwscwl-relatedbox",
    ".VCObjectBoxRelatedNewsItemSapo",
    ".readmore-body-box",
    ".VCSortableInPreviewMode[type='RelatedNewsBox' i]",
    ".VCSortableInPreviewMode[type='RelatedOneNews' i]",
    ".VCSortableInPreviewMode[type='credit' i]",
    "[type='credit' i]",
    ".social-share",
    ".share-social",
    ".detail-author",
    ".author-info",
    ".box-author-detail",
    ".detail-author-bot",
    "[itemprop='author']",
    ".advertisement",
    ".adsbygoogle",
    "[id^='google_ads']",
)

TEXT_NODE_SELECTOR = (
    "h2, h3, h4, p, li, blockquote, q, th, td, "
    ".quote-content, .quote-author-info .q-name"
)
ARTICLE_ID_RE = re.compile(r"-(\d{5,20})\.htm$", re.IGNORECASE)
JOB_ARTICLE_RE = re.compile(
    r"^/(?:tin-tuc|cam-nang-nghe-nghiep)/[^/?#]+-(\d{14,20})\.html$",
    re.IGNORECASE,
)
INVALID_WINDOWS_CHARS_RE = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}

ABBREVIATIONS = (
    "PGS.TS.", "GS.TS.", "TS.BS.", "BS.CKI.", "BS.CKII.",
    "TP. HCM", "TP.HCM", "T.Ư.", "Th.S.", "ThS.", "ĐH.", "ĐHQG.",
    "PGS.", "GS.", "TS.", "BS.", "KS.", "KTS.", "TP.", "H.", "Q.",
    "P.", "v.v.", "v.d.", "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.",
    "Inc.", "Ltd.",
)
PROTECTED_DOT = "\ue000"
ABBREVIATION_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(map(re.escape, sorted(ABBREVIATIONS, key=len, reverse=True)))
    + r")(?!\w)",
    re.IGNORECASE,
)
DOTTED_INITIALS_RE = re.compile(r"(?<!\w)(?:[^\W\d_]\.){2,}", re.UNICODE)
VIETNAMESE_UPPERCASE = (
    "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢ"
    "ÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
)
NAME_INITIAL_RE = re.compile(
    rf"(?<!\w)(?:[{VIETNAMESE_UPPERCASE}][^\W\d_'-]*\s+){{1,4}}"
    rf"[{VIETNAMESE_UPPERCASE}]\.(?=\s+[^\W\d_])",
    re.UNICODE,
)
SENTENCE_END_RE = re.compile(r"[.!?…]+[\"'”’»\)\]\}]*(?=\s+|$)")
REPORTING_CLAUSE_RE = re.compile(
    r"(?:ông|bà|anh|chị|cô|chú|họ|người này|thủ tướng|tổng bí thư|"
    r"bộ trưởng|đại diện|"
    rf"[{VIETNAMESE_UPPERCASE}][^\W\d_'-]*)\s+"
    r"(?:nói|hỏi|đáp|cho biết|kể|khẳng định|nhận định|giải thích|"
    r"thừa nhận|viết|tiếp lời)\b",
    re.IGNORECASE | re.UNICODE,
)
QUOTE_CONTINUATION_RE = re.compile(
    r"(?:rồi|và|nhưng|còn|mà|thì|sau đó|ông|bà|anh|chị|cô|họ|người này)\b",
    re.IGNORECASE | re.UNICODE,
)
MEDIA_CREDIT_RE = re.compile(
    r"^(?:xem\s+)?(?:ảnh|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh|nguồn)\s*:",
    re.IGNORECASE,
)
TRAILING_MEDIA_CREDIT_RE = re.compile(
    r"(?:^|(?<=[.!?…]))\s*"
    r"(?:ảnh|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh)\s*:\s*.*$",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
NAME_TOKEN_RE = re.compile(r"^[^\W\d_]+(?:[.'’][^\W\d_]+)*\.?$", re.UNICODE)


class CrawlError(RuntimeError):
    """Lỗi có thể hiển thị trực tiếp mà không cần traceback."""


@dataclass(frozen=True)
class Section:
    name: str
    url: str


@dataclass(frozen=True)
class MajorSection:
    name: str
    url: str
    subcategories: tuple[Section, ...] = ()


@dataclass(frozen=True)
class ArticleJob:
    article_id: str
    url: str
    target: Path


@dataclass(frozen=True)
class ArticleResult:
    url: str
    saved_files: int = 0
    skipped_files: int = 0
    error: str = ""


@dataclass(frozen=True)
class ListingPlan:
    url_template: str
    key: str

    def page_url(self, page: int) -> str:
        return self.url_template.format(key=self.key, page=page)


class RateLimiter:
    """Giãn thời điểm bắt đầu request giữa luồng và giữa các worker."""

    def __init__(self, delay: float, shared_file: Path | None = None) -> None:
        self.delay = max(0.0, delay)
        self.shared_file = shared_file.resolve() if shared_file is not None else None
        self._lock = threading.Lock()
        self._next_request = 0.0

    def wait(self) -> None:
        with self._lock:
            if self.shared_file is not None:
                self._wait_shared()
                return
            wait_seconds = self._next_request - time.monotonic()
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            self._next_request = time.monotonic() + self.delay

    def penalize(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        if not seconds:
            return
        with self._lock:
            if self.shared_file is not None:
                self._reserve_shared(seconds, penalty=True)
            else:
                self._next_request = max(
                    self._next_request, time.monotonic() + seconds
                )

    def _wait_shared(self) -> None:
        wait_seconds = self._reserve_shared(self.delay, penalty=False)
        if wait_seconds > 0:
            time.sleep(wait_seconds)

    def _reserve_shared(self, seconds: float, *, penalty: bool) -> float:
        assert self.shared_file is not None
        self.shared_file.parent.mkdir(parents=True, exist_ok=True)
        wait_seconds = 0.0
        with self.shared_file.open("a+b") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            self._acquire_file_lock(handle)
            try:
                handle.seek(1)
                raw = handle.read(80).decode("ascii", errors="ignore").strip()
                try:
                    next_request = float(raw) if raw else 0.0
                except ValueError:
                    next_request = 0.0
                now = time.monotonic()
                if next_request - now > max(3600.0, seconds * 4):
                    next_request = 0.0
                if penalty:
                    reserved_until = max(next_request, now + seconds)
                else:
                    reserved_at = max(now, next_request)
                    wait_seconds = reserved_at - now
                    spacing = seconds
                    if spacing == 0 and wait_seconds > 0:
                        spacing = RECOVERY_REQUEST_SPACING
                    reserved_until = reserved_at + spacing
                handle.seek(1)
                handle.truncate()
                handle.write(f"{reserved_until:.9f}".encode("ascii"))
                handle.flush()
            finally:
                self._release_file_lock(handle)
        return wait_seconds

    @staticmethod
    def _acquire_file_lock(handle: object) -> None:
        if msvcrt is not None:
            while True:
                try:
                    handle.seek(0)  # type: ignore[attr-defined]
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                    return
                except OSError:
                    time.sleep(0.005)
        elif fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)  # type: ignore[attr-defined]

    @staticmethod
    def _release_file_lock(handle: object) -> None:
        if msvcrt is not None:
            handle.seek(0)  # type: ignore[attr-defined]
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        elif fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]


_thread_local = threading.local()


def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def build_session() -> requests.Session:
    adapter = HTTPAdapter(max_retries=0, pool_connections=16, pool_maxsize=16)
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.7",
        }
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def worker_session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = build_session()
        _thread_local.session = session
    return session


def normalize_text(value: str) -> str:
    value = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()
    value = re.sub(r"\s+([,.;:!?%…\)\]\}”’])", r"\1", value)
    value = re.sub(r"([\(\[\{“‘])\s+", r"\1", value)
    return value


def is_official_host(host: str) -> bool:
    return host.lower().rstrip(".") in OFFICIAL_HOSTS


def normalize_tuoitre_url(raw_url: str, base_url: str = BASE_URL) -> str:
    url = urldefrag(urljoin(base_url, raw_url.strip())).url
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"}:
        raise CrawlError(f"URL không dùng HTTP(S): {url}")
    if parsed.username is not None or parsed.password is not None:
        raise CrawlError(f"URL chứa thông tin đăng nhập: {url}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise CrawlError(f"Cổng URL không hợp lệ: {url}") from exc
    if port not in {None, 80, 443} or not is_official_host(host):
        raise CrawlError(f"URL chuyển ra ngoài hệ thống Tuổi Trẻ: {url}")
    return urlunsplit(
        (parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def fetch_html(
    session: requests.Session, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    response: requests.Response | None = None
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            response = session.get(url, timeout=(10, 40), allow_redirects=True)
        except requests.RequestException:
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
            continue
        if response.status_code in RETRY_STATUS_CODES and attempt + 1 < MAX_FETCH_ATTEMPTS:
            status_code = response.status_code
            retry_after_text = response.headers.get("Retry-After", "").strip()
            try:
                retry_after = min(300.0, max(0.0, float(retry_after_text)))
            except ValueError:
                retry_after = float(min(2**attempt, 8))
            response.close()
            if status_code == 429:
                limiter.penalize(max(1.0, retry_after))
            else:
                time.sleep(retry_after + random.uniform(0.0, 0.25))
            continue
        response.raise_for_status()
        break
    if response is None:
        raise CrawlError(f"Không nhận được phản hồi HTML: {url}")
    final_url = normalize_tuoitre_url(response.url)
    content_type = response.headers.get("Content-Type", "").lower()
    if content_type and "html" not in content_type:
        raise CrawlError(f"Phản hồi không phải HTML ({content_type}): {url}")
    if len(response.content) > MAX_HTML_SIZE:
        raise CrawlError(
            f"Trang HTML lớn hơn {MAX_HTML_SIZE // 1024 // 1024} MB: {url}"
        )
    return response.content, final_url


def safe_name(value: str, fallback: str, max_length: int = 120) -> str:
    name = unicodedata.normalize("NFC", normalize_text(unquote(value)))
    name = INVALID_WINDOWS_CHARS_RE.sub("_", name).strip(" .")
    if not name or name.upper() in WINDOWS_RESERVED_NAMES:
        name = fallback
    return name[:max_length].rstrip(" .") or fallback


def article_id_from_url(url: str) -> str | None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in MAIN_HOSTS:
        match = ARTICLE_ID_RE.search(parsed.path)
        return match.group(1) if match else None
    if host == JOB_HOST:
        match = JOB_ARTICLE_RE.fullmatch(parsed.path)
        return f"vl{match.group(1)}" if match else None
    return None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_tuoitre_url(raw_url, base_url)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in MAIN_HOSTS:
        clean_url = urlunsplit(("https", "tuoitre.vn", parsed.path, "", ""))
        article_id = article_id_from_url(clean_url)
        return (clean_url, article_id) if article_id else None
    if host == JOB_HOST:
        if JOB_ARTICLE_RE.fullmatch(parsed.path) is None:
            return None
        clean_url = urlunsplit(("https", JOB_HOST, parsed.path, "", ""))
        article_id = article_id_from_url(clean_url)
        return (clean_url, article_id) if article_id else None
    return None


def article_filename(url: str, article_id: str) -> str:
    identity = article_id[2:] if article_id.startswith("vl") else article_id
    raw_stem = safe_name(
        Path(unquote(urlsplit(url).path)).stem,
        f"bai-bao-{identity}",
        max_length=240,
    )
    suffix = f"-{identity}"
    if raw_stem.endswith(suffix) and len(raw_stem) <= 170:
        stem = raw_stem
    else:
        base = raw_stem[:-len(suffix)] if raw_stem.endswith(suffix) else raw_stem
        base_limit = max(20, 170 - len(suffix))
        base = safe_name(base, "bai-bao", max_length=base_limit)
        stem = f"{base}{suffix}"
    return stem + ".txt"


def fold_for_match(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value.casefold()).replace("đ", "d")
    return "".join(
        character
        for character in normalized
        if unicodedata.category(character) != "Mn"
    )


def matches_filters(name: str, filters: list[str] | None) -> bool:
    if not filters:
        return True
    folded_name = fold_for_match(name)
    return any(fold_for_match(item) in folded_name for item in filters)


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = str(anchor.get("href", "")).strip()
    if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    try:
        url = normalize_tuoitre_url(href, base_url)
    except CrawlError:
        return None
    raw_name = anchor.get_text(" ", strip=True) or str(anchor.get("title") or "")
    name = normalize_text(raw_name)
    if not name:
        return None
    return Section(name=name, url=url)


def discover_navigation(
    homepage_html: bytes, limiter: RateLimiter | None = None
) -> list[MajorSection]:
    """Đọc menu đầy đủ; không coi Mới nhất/Xem nhiều là mục nội dung lớn."""
    del limiter
    soup = BeautifulSoup(homepage_html, "html.parser")
    menu = soup.select_one("ul.list_all_menu_main")
    if menu is None:
        raise CrawlError("Không tìm thấy menu chuyên mục đầy đủ của Tuổi Trẻ.")

    result: list[MajorSection] = []
    seen_major_urls: set[str] = set()
    for item in menu.find_all("li", recursive=False):
        anchor = item.find("a", class_="name_menu_main", href=True, recursive=False)
        if anchor is None:
            continue
        major = _section_from_anchor(anchor, BASE_URL)
        if major is None or major.url in seen_major_urls:
            continue
        subcategories: list[Section] = []
        seen_sub_urls: set[str] = set()
        sub_menu = item.find("ul", class_="sub_all_menu_main", recursive=False)
        if sub_menu is not None:
            for sub_anchor in sub_menu.select("a[href]"):
                section = _section_from_anchor(sub_anchor, major.url)
                if section is None or section.url in seen_sub_urls:
                    continue
                subcategories.append(section)
                seen_sub_urls.add(section.url)
        result.append(
            MajorSection(major.name, major.url, tuple(subcategories))
        )
        seen_major_urls.add(major.url)

    if not result:
        raise CrawlError("Menu Tuổi Trẻ không có mục báo hợp lệ.")
    return result


def extract_article_links(
    soup: BeautifulSoup, page_url: str, *, landing: bool = False
) -> list[tuple[str, str]]:
    selectors = (
        ".box-category-item .box-category-link-title[href]",
        ".box-category-item h3 a[href]",
        ".box-category-item h2 a[href]",
        ".video-list a[href]",
        ".item-news h3 a[href]",
        ".news-item h3 a[href]",
        ".list-news h3 a[href]",
    )
    anchors: list[Tag] = []
    seen_nodes: set[int] = set()
    for selector in selectors:
        for anchor in soup.select(selector):
            marker = id(anchor)
            if marker not in seen_nodes:
                anchors.append(anchor)
                seen_nodes.add(marker)
    if not anchors:
        scope = (
            soup.select_one("#load-list-news")
            or soup.select_one(".list__listing")
            or soup.select_one("main")
            or soup
        )
        anchors = list(scope.select("a[href]"))

    result: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    for anchor in anchors:
        parsed = canonical_article_url(str(anchor.get("href", "")), page_url)
        if parsed is None or parsed[1] in seen_ids:
            continue
        result.append(parsed)
        seen_ids.add(parsed[1])
    if result or not landing:
        return result

    scope = soup.select_one("main") or soup.select_one(".wapper") or soup
    for anchor in scope.select("a[href]"):
        parsed = canonical_article_url(str(anchor.get("href", "")), page_url)
        if parsed is None or parsed[1] in seen_ids:
            continue
        result.append(parsed)
        seen_ids.add(parsed[1])
    return result


def _hidden_value(soup: BeautifulSoup, element_id: str) -> str:
    node = soup.select_one(f"#{element_id}[value]")
    return normalize_text(str(node.get("value", ""))) if node is not None else ""


def listing_plan(soup: BeautifulSoup, landing_url: str) -> ListingPlan | None:
    thread_id = _hidden_value(soup, "hdThreadId")
    if thread_id.isdigit():
        return ListingPlan(
            "https://tuoitre.vn/timeline-thread/{key}/trang-{page}.htm",
            thread_id,
        )

    path = urlsplit(landing_url).path.casefold()
    if path.startswith("/video/"):
        page_key = _hidden_value(soup, "hdPageUrl")
        zone_id = _hidden_value(soup, "hdZoneId")
        if page_key and re.fullmatch(r"[\w-]+", page_key, re.UNICODE):
            return ListingPlan(
                "https://tuoitre.vn/"
                "timeline-videomostviewormoststarsorlatestnews/"
                "{key}/trang-{page}.htm",
                page_key,
            )
        if zone_id.isdigit() and zone_id != "0":
            return ListingPlan(
                "https://tuoitre.vn/timeline-video/{key}/trang-{page}.htm",
                zone_id,
            )

    zone_id = _hidden_value(soup, "hdZoneId")
    if zone_id.isdigit() and zone_id != "0":
        return ListingPlan(
            "https://tuoitre.vn/timeline/{key}/trang-{page}.htm",
            zone_id,
        )
    return None


def _static_page_url(landing_url: str, page: int) -> str | None:
    parsed = urlsplit(landing_url)
    if (parsed.hostname or "").lower().rstrip(".") not in MAIN_HOSTS:
        return None
    if not parsed.path.lower().endswith(".htm"):
        return None
    base_path = parsed.path[:-4].rstrip("/")
    return urlunsplit(("https", "tuoitre.vn", f"{base_path}/trang-{page}.htm", "", ""))


def _collect_job_portal_articles(
    session: requests.Session,
    section: Section,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
    on_articles: Callable[[list[tuple[str, str]], int, int], None] | None,
    show_progress: Callable[[str], None],
) -> tuple[list[tuple[str, str]], list[str]]:
    del section
    articles: list[tuple[str, str]] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    fingerprints: set[tuple[str, ...]] = set()
    page_counter = 0
    templates = (
        ("https://vieclam.tuoitre.vn/tin-tuc.html", "https://vieclam.tuoitre.vn/tin-tuc-trang-{page}.html"),
        ("https://vieclam.tuoitre.vn/cam-nang-nghe-nghiep.html", "https://vieclam.tuoitre.vn/cam-nang-nghe-nghiep-trang-{page}.html"),
    )
    for landing_url, template in templates:
        page = 0
        while max_pages == 0 or page < max_pages:
            url = landing_url if page == 0 else template.format(page=page + 1)
            page += 1
            page_counter += 1
            show_progress(
                f"Việc làm: đang tải trang {page} | đã tìm thấy {len(articles)} bài"
            )
            try:
                html, final_url = fetch_html(session, url, limiter)
            except (CrawlError, requests.RequestException) as exc:
                errors.append(f"{url}\t{normalize_text(str(exc))}")
                break
            page_articles = extract_article_links(
                BeautifulSoup(html, "html.parser"), final_url, landing=True
            )
            fingerprint = tuple(article_id for _, article_id in page_articles)
            if not fingerprint or fingerprint in fingerprints:
                break
            fingerprints.add(fingerprint)
            new_items: list[tuple[str, str]] = []
            for article_url, article_id in page_articles:
                if article_id in seen_ids:
                    continue
                seen_ids.add(article_id)
                articles.append((article_url, article_id))
                new_items.append((article_url, article_id))
                if max_articles and len(articles) >= max_articles:
                    break
            if new_items and on_articles is not None:
                on_articles(new_items, page_counter, len(articles))
            if max_articles and len(articles) >= max_articles:
                return articles, errors
            # Trang đầu của feed có thể trùng toàn bộ landing. Vẫn phải thử
            # trang kế tiếp; chỉ response rỗng hoặc fingerprint lặp mới là hết.
            if not new_items:
                continue
    return articles, errors


def collect_section_articles(
    session: requests.Session,
    section: Section,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
    on_articles: Callable[[list[tuple[str, str]], int, int], None] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    errors: list[str] = []
    articles: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    fingerprints: set[tuple[str, ...]] = set()

    def show_progress(message: str) -> None:
        if on_progress is not None:
            on_progress(message)
        else:
            print(f"\r    {message}", end="", flush=True)

    if (urlsplit(section.url).hostname or "").lower().rstrip(".") == JOB_HOST:
        result = _collect_job_portal_articles(
            session,
            section,
            max_pages,
            max_articles,
            limiter,
            on_articles,
            show_progress,
        )
        if on_progress is None:
            print(flush=True)
        return result

    show_progress(f"{section.name}: đang đọc thông tin phân trang")
    try:
        landing_html, landing_url = fetch_html(session, section.url, limiter)
    except (CrawlError, requests.RequestException) as exc:
        errors.append(f"{section.url}\t{normalize_text(str(exc))}")
        return articles, errors

    landing_soup = BeautifulSoup(landing_html, "html.parser")
    plan = listing_plan(landing_soup, landing_url)
    landing_articles = extract_article_links(landing_soup, landing_url, landing=True)
    new_landing: list[tuple[str, str]] = []
    for article_url, article_id in landing_articles:
        if article_id in seen_ids:
            continue
        seen_ids.add(article_id)
        articles.append((article_url, article_id))
        new_landing.append((article_url, article_id))
        if max_articles and len(articles) >= max_articles:
            break
    if new_landing and on_articles is not None:
        on_articles(new_landing, 0, len(articles))
    if max_articles and len(articles) >= max_articles:
        return articles, errors

    page_number = 0
    while max_pages == 0 or page_number < max_pages:
        page_number += 1
        page_url = (
            plan.page_url(page_number)
            if plan is not None
            else _static_page_url(landing_url, page_number)
        )
        if page_url is None:
            break
        show_progress(
            f"{section.name}: đang tải trang {page_number} | "
            f"đã tìm thấy {len(articles)} bài"
        )
        try:
            html, final_url = fetch_html(session, page_url, limiter)
        except (CrawlError, requests.RequestException) as exc:
            errors.append(f"{page_url}\t{normalize_text(str(exc))}")
            break
        page_articles = (
            extract_article_links(BeautifulSoup(html, "html.parser"), final_url)
            if html.strip()
            else []
        )
        fingerprint = tuple(article_id for _, article_id in page_articles)
        if not fingerprint or fingerprint in fingerprints:
            break
        fingerprints.add(fingerprint)

        new_page_articles: list[tuple[str, str]] = []
        limit_reached = False
        for article_url, article_id in page_articles:
            if article_id in seen_ids:
                continue
            seen_ids.add(article_id)
            articles.append((article_url, article_id))
            new_page_articles.append((article_url, article_id))
            if max_articles and len(articles) >= max_articles:
                limit_reached = True
                break
        # Timeline trang 1 thường lặp các bài nổi bật đã lấy từ landing. Không
        # được dừng ở đây vì trang 2 trở đi vẫn chứa các bài cũ hơn chưa thấy.
        if not new_page_articles:
            show_progress(
                f"{section.name}: trang {page_number} trùng landing | "
                f"đã tìm thấy {len(articles)} bài"
            )
            continue
        if on_articles is not None:
            on_articles(new_page_articles, page_number, len(articles))
        show_progress(
            f"{section.name}: đã quét trang {page_number} | "
            f"đã tìm thấy {len(articles)} bài"
        )
        if limit_reached:
            break

    if not articles:
        errors.append(f"{section.url}\tMục không có danh sách bài Tuổi Trẻ hợp lệ")
    if on_progress is None:
        print(flush=True)
    return articles, errors


def first_text(soup: BeautifulSoup, selectors: Iterable[str]) -> str:
    for selector in selectors:
        node = soup.select_one(selector)
        if node is None:
            continue
        value = (
            node.get("content")
            if node.name == "meta"
            else node.get_text(" ", strip=True)
        )
        if value and (text := normalize_text(str(value))):
            return text
    return ""


def remove_nodes(container: Tag, selectors: Iterable[str]) -> None:
    for selector in selectors:
        for node in list(container.select(selector)):
            node.decompose()


def extract_author_markers(soup: BeautifulSoup) -> set[str]:
    markers: set[str] = set()

    def add_marker(raw: str) -> None:
        text = normalize_text(raw)
        if not text:
            return
        candidates = {text, normalize_text(EMAIL_RE.sub("", text))}
        for candidate in tuple(candidates):
            candidate = re.sub(
                r"^(?:tác giả|bài(?:\s+và\s+ảnh)?|nội dung(?:\s+và\s+ảnh)?|"
                r"tin,?\s*ảnh|thực hiện|ảnh)\s*:\s*",
                "",
                candidate,
                flags=re.IGNORECASE,
            )
            candidates.add(normalize_text(candidate.strip(" -–—|,")))
        markers.update(candidate.casefold() for candidate in candidates if candidate)

    selectors = (
        ".detail-author",
        ".author-info",
        ".box-author-detail",
        ".detail-author-bot",
        "[itemprop='author'] [itemprop='name']",
        "meta[name='author']",
        "[class*='byline' i]",
    )
    for selector in selectors:
        for node in soup.select(selector):
            raw = (
                str(node.get("content", ""))
                if node.name == "meta"
                else node.get_text(" ", strip=True)
            )
            add_marker(raw)

    def collect_json_authors(value: object) -> None:
        if isinstance(value, list):
            for item in value:
                collect_json_authors(item)
            return
        if not isinstance(value, dict):
            return
        author = value.get("author")
        authors = author if isinstance(author, list) else [author]
        for item in authors:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                add_marker(item["name"])
            elif isinstance(item, str):
                add_marker(item)
        for child in value.values():
            if child is not author:
                collect_json_authors(child)

    for script in soup.select("script[type='application/ld+json']"):
        try:
            collect_json_authors(json.loads(script.get_text()))
        except (json.JSONDecodeError, TypeError):
            continue
    return markers


def looks_like_old_byline(value: str) -> bool:
    text = normalize_text(value)
    if not text or len(text) > 100 or re.search(r"[\d:!?]", text):
        return False
    if text.endswith((".", "…", ",", ";")):
        return False
    authors = re.split(r"\s+(?:-|–|—|&|và)\s+", text, flags=re.IGNORECASE)
    if not 1 <= len(authors) <= 5:
        return False
    for author in authors:
        tokens = author.split()
        if not 2 <= len(tokens) <= 6:
            return False
        for token in tokens:
            if not NAME_TOKEN_RE.fullmatch(token):
                return False
            letters = [character for character in token if character.isalpha()]
            if not letters or not letters[0].isupper():
                return False
    return True


def is_known_author_line(value: str, markers: set[str]) -> bool:
    text = normalize_text(value)
    if not text:
        return False
    without_email = normalize_text(EMAIL_RE.sub("", text)).strip(" -–—|,")
    folded_values = {text.casefold(), without_email.casefold()}
    for folded in tuple(folded_values):
        folded_values.add(
            re.sub(
                r"^(?:tác giả|bài(?:\s+và\s+ảnh)?|nội dung(?:\s+và\s+ảnh)?|"
                r"tin,?\s*ảnh|thực hiện|ảnh)\s*:\s*",
                "",
                folded,
                flags=re.IGNORECASE,
            ).strip(" -–—|,")
        )
    return bool(folded_values & markers)


def trim_trailing_byline(blocks: list[str], author_markers: set[str]) -> list[str]:
    cleaned = list(blocks)
    while cleaned:
        tail = normalize_text(cleaned[-1])
        if (
            is_known_author_line(tail, author_markers)
            or re.fullmatch(
                r"(?:tác giả|bài(?:\s+và\s+ảnh)?|nội dung(?:\s+và\s+ảnh)?|"
                r"tin,?\s*ảnh|thực hiện|ảnh|nguồn)\s*:\s*\S.{0,160}",
                tail,
                flags=re.IGNORECASE,
            )
            or looks_like_old_byline(tail)
        ):
            cleaned.pop()
            continue
        break
    return cleaned


def remove_legacy_media_wrappers(container: Tag) -> None:
    for table in list(container.select("table")):
        if table.parent is None or table.select_one("img, picture, video") is None:
            continue
        classes = " ".join(str(item) for item in (table.get("class") or [])).lower()
        text = normalize_text(table.get_text(" ", strip=True))
        centered = bool(
            table.select_one("[align='center'], [style*='text-align: center']")
        )
        if "image" in classes or "slide_content" in classes or centered or len(text) <= 800:
            table.decompose()

    for node in list(
        container.select(
            "p[align='center'], div[align='center'], "
            "p[style*='text-align: center'], div[style*='text-align: center']"
        )
    ):
        if node.parent is None:
            continue
        text = normalize_text(node.get_text(" ", strip=True))
        if text and len(text) <= 400 and node.find(("em", "i")) is not None:
            node.decompose()


def extract_text_blocks(container: Tag, author_markers: set[str]) -> list[str]:
    remove_legacy_media_wrappers(container)
    remove_nodes(container, MEDIA_SELECTORS)
    remove_nodes(container, NOISE_SELECTORS)
    blocks: list[str] = []
    for node in container.select(TEXT_NODE_SELECTOR):
        if node.select_one(TEXT_NODE_SELECTOR):
            continue
        style = str(node.get("style", "")).replace(" ", "").lower()
        classes = " ".join(str(item) for item in (node.get("class") or [])).lower()
        if (
            str(node.get("align", "")).lower() == "right"
            or "text-align:right" in style
            or "author" in classes
            or "byline" in classes
        ):
            continue
        for child in list(node.select("i, em, span")):
            child_text = normalize_text(child.get_text(" ", strip=True))
            if MEDIA_CREDIT_RE.match(child_text):
                child.decompose()
        text = normalize_text(node.get_text(" ", strip=True))
        text = normalize_text(TRAILING_MEDIA_CREDIT_RE.sub("", text))
        if not text or MEDIA_CREDIT_RE.match(text):
            continue
        if is_known_author_line(text, author_markers):
            continue
        folded = text.casefold()
        if not blocks or blocks[-1].casefold() != folded:
            blocks.append(text)

    if not blocks:
        for node in container.find_all("div"):
            if node.find(("div", "p", "h2", "h3", "h4", "li", "table")):
                continue
            text = normalize_text(node.get_text(" ", strip=True))
            if text and not MEDIA_CREDIT_RE.match(text):
                blocks.append(text)
    return blocks


def _hide_dots(match: re.Match[str]) -> str:
    return match.group(0).replace(".", PROTECTED_DOT)


def split_vietnamese_sentences(value: str) -> list[str]:
    text = normalize_text(value)
    if not text:
        return []
    protected = re.sub(r"(?<=\d)\.(?=\d)", PROTECTED_DOT, text)
    protected = ABBREVIATION_RE.sub(_hide_dots, protected)
    protected = DOTTED_INITIALS_RE.sub(_hide_dots, protected)
    protected = NAME_INITIAL_RE.sub(_hide_dots, protected)

    sentences: list[str] = []
    start = 0
    for match in SENTENCE_END_RE.finditer(protected):
        next_position = match.end()
        while next_position < len(protected) and protected[next_position].isspace():
            next_position += 1
        ending = match.group(0)
        following = protected[next_position:]
        if any(character in ending for character in '\"”’»') and (
            REPORTING_CLAUSE_RE.match(following)
            or QUOTE_CONTINUATION_RE.match(following)
        ):
            continue
        sentence = protected[start:match.end()].replace(PROTECTED_DOT, ".").strip()
        if sentence:
            sentences.append(sentence)
        start = next_position
    tail = protected[start:].replace(PROTECTED_DOT, ".").strip()
    if tail:
        sentences.append(tail)
    return sentences


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    title = first_text(
        soup,
        (
            "h1.detail-title[data-role='title']",
            "h1.detail-title",
            "h2.article-title",
            "article h1",
            "meta[property='og:title']",
            "title",
        ),
    )
    description = first_text(
        soup,
        (
            "p.detail-sapo[data-role='sapo']",
            ".detail-sapo",
            ".main-content-body > h3",
        ),
    )
    author_markers = extract_author_markers(soup)

    container = None
    for selector in ARTICLE_CONTAINER_SELECTORS:
        candidates = soup.select(selector)
        if candidates:
            container = max(
                candidates, key=lambda node: len(node.get_text(" ", strip=True))
            )
            break
    blocks = extract_text_blocks(container, author_markers) if container else []
    blocks = trim_trailing_byline(blocks, author_markers)

    ordered_blocks = list(blocks)
    if description and not any(
        description.casefold() == item.casefold() for item in ordered_blocks
    ):
        ordered_blocks.insert(0, description)
    if title and not any(title.casefold() == item.casefold() for item in ordered_blocks):
        ordered_blocks.insert(0, title)
    if not ordered_blocks:
        raise CrawlError("Trang không có vùng nội dung bài Tuổi Trẻ hợp lệ.")

    lines: list[str] = []
    for block in ordered_blocks:
        for sentence in split_vietnamese_sentences(block):
            if sentence and (not lines or lines[-1].casefold() != sentence.casefold()):
                lines.append(sentence)
    if not lines:
        raise CrawlError("Không còn văn bản sau khi bỏ ảnh, video và tên tác giả.")
    return lines


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(text)
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def existing_text_is_conforming(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False
    return bool(lines) and all(line and line == line.strip() for line in lines)


def download_article_job(
    job: ArticleJob, overwrite: bool, limiter: RateLimiter
) -> ArticleResult:
    if not overwrite and existing_text_is_conforming(job.target):
        return ArticleResult(url=job.url, skipped_files=1)
    try:
        html, final_url = fetch_html(worker_session(), job.url, limiter)
        if article_id_from_url(final_url) != job.article_id:
            raise CrawlError(f"Bài đã chuyển sang URL không hợp lệ: {final_url}")
        lines = extract_article_lines(html)
        content = "\n".join(line for line in lines if line.strip()) + "\n"
        if "\n\n" in content:
            raise CrawlError("Bộ tách câu tạo ra dòng trắng ngoài ý muốn.")
        write_text_atomic(job.target, content)
        return ArticleResult(url=job.url, saved_files=1)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return ArticleResult(url=job.url, error=normalize_text(str(exc)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự đọc menu Tuổi Trẻ và tải toàn bộ mục con; mỗi câu nằm trên một "
            "dòng TXT, không kèm chú thích ảnh hoặc tên tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo Tuổi Trẻ)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục; 0 = quét đến khi hết bài",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=0,
        help="Số bài tối đa mỗi mục; 0 = không giới hạn",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Số bài tải đồng thời, từ 1 đến 16 (mặc định: 2)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Khoảng cách tối thiểu giữa request, tính bằng giây",
    )
    parser.add_argument("--shared-rate-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--major",
        action="append",
        help="Chỉ tải mục lớn khớp tên này; có thể dùng nhiều lần",
    )
    parser.add_argument("--major-exact", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--assigned-major-name", help=argparse.SUPPRESS)
    parser.add_argument("--assigned-major-url", help=argparse.SUPPRESS)
    parser.add_argument(
        "--assigned-subcategory-name", action="append", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--assigned-subcategory-url", action="append", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--subcategory",
        action="append",
        help="Chỉ tải mục con khớp tên này; có thể dùng nhiều lần",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Ghi đè TXT; mặc định bỏ qua file đã đúng định dạng",
    )
    parser.add_argument("--error-log", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--status-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--list-sections",
        action="store_true",
        help="Chỉ in cây chuyên mục Tuổi Trẻ rồi thoát",
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0:
        raise CrawlError("--pages không được âm; dùng 0 để quét đến hết.")
    if args.max_articles < 0:
        raise CrawlError("--max-articles không được âm.")
    if not 1 <= args.workers <= 16:
        raise CrawlError("--workers phải từ 1 đến 16.")
    if args.delay < 0:
        raise CrawlError("--delay không được âm.")
    has_assigned_name = bool(args.assigned_major_name)
    has_assigned_url = bool(args.assigned_major_url)
    if has_assigned_name != has_assigned_url:
        raise CrawlError(
            "--assigned-major-name và --assigned-major-url phải đi cùng nhau."
        )
    if has_assigned_name and args.major:
        raise CrawlError("Không dùng --major cùng mục đã gán cho worker.")
    names = args.assigned_subcategory_name or []
    urls = args.assigned_subcategory_url or []
    if len(names) != len(urls):
        raise CrawlError("Số tên và URL mục con được gán phải bằng nhau.")
    if names and not has_assigned_name:
        raise CrawlError("Mục con được gán phải đi cùng mục lớn được gán.")


def sections_for_major(
    major: MajorSection, subcategory_filters: list[str] | None
) -> list[Section]:
    # Không tự tạo "Tất cả". Nếu báo không có submenu, dùng chính trang mục lớn
    # dưới đúng tên thật của mục đó.
    candidates = list(major.subcategories)
    if not candidates:
        candidates = [Section(name=major.name, url=major.url)]
    return [
        section
        for section in candidates
        if matches_filters(section.name, subcategory_filters)
    ]


def print_navigation(
    majors: list[MajorSection], subcategory_filters: list[str] | None = None
) -> None:
    for major in majors:
        print(f"{major.name} ({major.url})")
        for section in sections_for_major(major, subcategory_filters):
            print(f"  - {section.name} ({section.url})")


def crawl(args: argparse.Namespace) -> int:
    validate_args(args)
    if args.error_log is not None:
        try:
            args.error_log.resolve().unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa log lỗi cũ: {normalize_text(str(exc))}",
                file=sys.stderr,
            )

    status_file = args.status_file.resolve() if args.status_file is not None else None
    last_status_write = 0.0
    status_warning_emitted = False
    if status_file is not None:
        try:
            status_file.unlink(missing_ok=True)
        except OSError:
            pass

    def publish_status(message: str, *, force: bool = False) -> None:
        nonlocal last_status_write, status_warning_emitted
        if status_file is None:
            return
        now = time.monotonic()
        if not force and now - last_status_write < STATUS_UPDATE_INTERVAL:
            return
        try:
            write_text_atomic(status_file, normalize_text(message) + "\n")
            last_status_write = now
        except OSError as exc:
            if not status_warning_emitted:
                print(
                    "Cảnh báo: không thể cập nhật tiến trình worker: "
                    f"{normalize_text(str(exc))}",
                    file=sys.stderr,
                )
                status_warning_emitted = True

    publish_status("Đang khởi động", force=True)
    limiter = RateLimiter(args.delay, shared_file=args.shared_rate_file)
    main_session = build_session()

    if args.assigned_major_name and args.assigned_major_url:
        assigned_subcategories = tuple(
            Section(name=normalize_text(name), url=normalize_tuoitre_url(url))
            for name, url in zip(
                args.assigned_subcategory_name or [],
                args.assigned_subcategory_url or [],
                strict=True,
            )
        )
        majors = [
            MajorSection(
                name=normalize_text(args.assigned_major_name),
                url=normalize_tuoitre_url(args.assigned_major_url),
                subcategories=assigned_subcategories,
            )
        ]
        print(
            f"Đang xử lý mục được giao: {majors[0].name} "
            f"({len(sections_for_major(majors[0], args.subcategory))} mục con)"
        )
    else:
        print("Đang đọc menu đầy đủ và các mục con Tuổi Trẻ...")
        homepage_html, _ = fetch_html(main_session, BASE_URL, limiter)
        discovered = discover_navigation(homepage_html, limiter)
        majors = [
            major for major in discovered if matches_filters(major.name, args.major)
        ]
        if args.major_exact and args.major:
            exact_names = {fold_for_match(name) for name in args.major}
            majors = [
                major
                for major in discovered
                if fold_for_match(major.name) in exact_names
            ]

    if not majors:
        raise CrawlError("Không có mục lớn nào khớp bộ lọc --major.")
    section_count = sum(
        len(sections_for_major(major, args.subcategory)) for major in majors
    )
    if not section_count:
        raise CrawlError("Không có mục con nào khớp bộ lọc --subcategory.")
    publish_status(f"Đã nhận {section_count} mục con", force=True)
    if args.list_sections:
        print_navigation(majors, args.subcategory)
        return 0

    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    saved_files = 0
    skipped_files = 0
    failed_articles = 0
    completed_articles = 0
    submitted_articles = 0
    listing_error_count = 0
    pending: dict[Future[ArticleResult], ArticleJob] = {}
    scheduled_targets: set[Path] = set()
    max_pending = max(args.workers * 4, 4)
    live_width = 0

    def download_status() -> str:
        return (
            f"xử lý {completed_articles}/{submitted_articles} | "
            f"lưu {saved_files} | bỏ qua {skipped_files} | "
            f"đang tải/chờ {len(pending)} | lỗi bài {failed_articles}"
        )

    def update_live_line(message: str) -> None:
        nonlocal live_width
        publish_status(message)
        live_width = max(live_width, len(message))
        print(f"\r    {message.ljust(live_width)}", end="", flush=True)

    def record_completed(future: Future[ArticleResult]) -> None:
        nonlocal completed_articles, failed_articles, saved_files, skipped_files
        job = pending.pop(future)
        completed_articles += 1
        try:
            result = future.result()
        except Exception as exc:  # Bảo vệ vòng crawl trước lỗi ngoài dự kiến.
            failed_articles += 1
            errors.append(
                f"{job.url}\t{normalize_text(str(exc)) or exc.__class__.__name__}"
            )
            return
        saved_files += result.saved_files
        skipped_files += result.skipped_files
        if result.error:
            failed_articles += 1
            errors.append(f"{result.url}\t{result.error}")

    def harvest_completed(block: bool) -> None:
        if not pending:
            return
        if block:
            done, _ = wait(tuple(pending), return_when=FIRST_COMPLETED)
        else:
            done = {future for future in pending if future.done()}
        for future in done:
            record_completed(future)

    def report_listing_progress(message: str) -> None:
        harvest_completed(block=False)
        update_live_line(f"{message} | {download_status()}")

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for major in majors:
            major_folder = output_root / safe_name(major.name, "Mục khác")
            sections = sections_for_major(major, args.subcategory)
            print(f"\n[{major.name}] Có {len(sections)} mục con cần quét.", flush=True)
            for section_index, section in enumerate(sections, start=1):
                folder = major_folder / safe_name(section.name, "Mục khác")
                folder.mkdir(parents=True, exist_ok=True)
                publish_status(
                    f"{section.name}: bắt đầu {section_index}/{len(sections)} | "
                    f"{download_status()}",
                    force=True,
                )
                print(
                    f"\n[{major.name} > {section.name}] Quét và tải song song...",
                    flush=True,
                )

                def enqueue_articles(
                    page_articles: list[tuple[str, str]],
                    page_number: int,
                    total_found: int,
                    target_folder: Path = folder,
                    section_name: str = section.name,
                ) -> None:
                    nonlocal submitted_articles
                    for url, article_id in page_articles:
                        target = target_folder / article_filename(url, article_id)
                        if target in scheduled_targets:
                            continue
                        while len(pending) >= max_pending:
                            harvest_completed(block=True)
                            update_live_line(
                                f"{section_name}: trang {page_number} | "
                                f"tìm {total_found} bài | {download_status()}"
                            )
                        job = ArticleJob(article_id, url, target)
                        pending[
                            executor.submit(
                                download_article_job, job, args.overwrite, limiter
                            )
                        ] = job
                        scheduled_targets.add(target)
                        submitted_articles += 1

                section_articles, section_errors = collect_section_articles(
                    main_session,
                    section,
                    max_pages=args.pages,
                    max_articles=args.max_articles,
                    limiter=limiter,
                    on_articles=enqueue_articles,
                    on_progress=report_listing_progress,
                )
                errors.extend(section_errors)
                listing_error_count += len(section_errors)
                harvest_completed(block=False)
                section_summary = (
                    f"{section.name}: quét xong {len(section_articles)} bài "
                    f"({section_index}/{len(sections)}) | {download_status()}"
                )
                publish_status(section_summary, force=True)
                print(f"  {section_summary}", flush=True)

        while pending:
            harvest_completed(block=True)
            update_live_line(f"Hoàn tất hàng tải | {download_status()}")
        if submitted_articles:
            print(flush=True)

    if not submitted_articles:
        raise CrawlError("Không tìm thấy bài báo nào trong các mục đã chọn.")

    if errors:
        error_log = (
            args.error_log.resolve()
            if args.error_log is not None
            else output_root / "_crawl_errors.txt"
        )
        write_text_atomic(error_log, "\n".join(normalize_text(x) for x in errors) + "\n")
        print(f"Chi tiết lỗi: {error_log}")
    elif args.error_log is not None:
        try:
            args.error_log.resolve().unlink(missing_ok=True)
        except OSError:
            pass

    final_summary = (
        f"Hoàn tất {submitted_articles} bài. Đã lưu {saved_files} tệp, "
        f"bỏ qua {skipped_files} tệp có sẵn, lỗi {failed_articles} bài, "
        f"lỗi quét {listing_error_count} mục/trang."
    )
    publish_status(final_summary, force=True)
    print(final_summary)
    return 0


def cleanup_python_cache() -> None:
    """Chỉ xóa bytecode Tuổi Trẻ, không đụng cache crawler báo khác."""
    if os.environ.get("TUOITRE_SKIP_CACHE_CLEANUP") == "1":
        return
    cache_dir = Path(__file__).resolve().parent / "__pycache__"
    if not cache_dir.is_dir():
        return
    try:
        for pattern in ("tuoitre_to_txt.*.pyc", "tuoitre_parallel.*.pyc"):
            for item in cache_dir.glob(pattern):
                item.unlink(missing_ok=True)
        if not any(cache_dir.iterdir()):
            cache_dir.rmdir()
    except OSError as exc:
        print(
            f"Cảnh báo: không thể xóa hết cache Tuổi Trẻ: {normalize_text(str(exc))}",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    configure_console_encoding()
    try:
        args = parse_args(argv)
        try:
            return crawl(args)
        except KeyboardInterrupt:
            print("\nĐã dừng theo yêu cầu của người dùng.", file=sys.stderr)
            return 130
        except (CrawlError, OSError, requests.RequestException) as exc:
            print(f"Lỗi: {normalize_text(str(exc))}", file=sys.stderr)
            return 1
    finally:
        cleanup_python_cache()


if __name__ == "__main__":
    raise SystemExit(main())
