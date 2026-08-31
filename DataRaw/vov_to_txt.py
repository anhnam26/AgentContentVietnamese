"""Thu thập bài từ Báo điện tử VOV theo mục lớn/mục con và lưu TXT."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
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


sys.dont_write_bytecode = True

HOME_URL = "http://vov.vn/Home"
BASE_URL = "http://vov.vn/"
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo VOV"
MAX_HTML_SIZE = 24 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
STATUS_UPDATE_INTERVAL = 0.25

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

NEWS_HOSTS = {"vov.vn", "www.vov.vn"}
ALLOWED_HOSTS = NEWS_HOSTS
# Một số bài cũ của VOV không có chữ ``post`` trước mã bài.
ARTICLE_ID_RE = re.compile(
    r"-(?:post)?(?P<article>\d{6,})\.vov$", re.IGNORECASE
)
INVALID_WINDOWS_CHARS_RE = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}

MEDIA_SELECTORS = (
    "figure",
    "figcaption",
    "picture",
    "img",
    "video",
    "audio",
    "source",
    "iframe",
    "article.inner-article",
    ".inner-article",
    ".article-media",
    ".article__media",
    ".media-caption",
    ".image-caption",
    ".video-caption",
    ".footer-description",
    ".PhotoCMS_Caption",
    ".PhotoCMS_Author",
    ".VideoCMS_Caption",
    ".VCSortableInPreviewMode[type='Photo']",
    ".VCSortableInPreviewMode[type='Video']",
    ".VCSortableInPreviewMode[type='VideoStream']",
    ".VCSortableInPreviewMode[type='Audio']",
    ".VCSortableInPreviewMode[type='AudioStream']",
    ".VCSortableInPreviewMode[type='RelatedNewsBox']",
    ".VCSortableInPreviewMode[type='embed-link-preview']",
    ".VCSortableInPreviewMode[type='insertembedcode']",
    ".VCSortableInPreviewMode[type='quiz']",
    ".VCSortableInPreviewMode[type='quizv2']",
)
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    ".article-author",
    ".article__author",
    ".video__author",
    ".infographic__author",
    ".author-box",
    ".speed",
    ".audiobook-related",
    ".news-list-live__meta",
    ".article__inner-story",
    ".embedded-entity.audio_file",
    ".embedded-entity.video_file",
    ".vovvn-article-related",
    ".article-related",
    ".box-related",
    ".kbwscwl-relatedbox",
    ".related-news",
    ".detail-related",
    ".detail-link-related",
    ".boxsamecate",
    "[class*='advert']",
    "[class*='social']",
    "[class*='share']",
    "[id^='admzone']",
    "[data-role='author']",
)
TEXT_NODE_SELECTOR = "h2, h3, h4, h5, p, li, blockquote, q, th, td"

ABBREVIATIONS = (
    "PGS.TS.",
    "GS.TS.",
    "TS.BS.",
    "BS.CKI.",
    "BS.CKII.",
    "TP. HCM",
    "TP.HCM",
    "T.Ư.",
    "Th.S.",
    "ThS.",
    "ĐH.",
    "ĐHQG.",
    "PGS.",
    "GS.",
    "TS.",
    "BS.",
    "KS.",
    "KTS.",
    "TP.",
    "Q.",
    "P.",
    "H.",
    "v.v.",
    "v.d.",
    "Mr.",
    "Mrs.",
    "Ms.",
    "Dr.",
    "Prof.",
    "Inc.",
    "Ltd.",
)
PROTECTED_DOT = "\ue000"
ABBREVIATION_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(map(re.escape, sorted(ABBREVIATIONS, key=len, reverse=True)))
    + r")(?!\w)",
    re.IGNORECASE,
)
DOTTED_INITIALS_RE = re.compile(r"(?<!\w)(?:[^\W\d_]\.){2,}", re.UNICODE)
DOMAIN_RE = re.compile(
    r"\b(?:[a-z0-9-]+\.)+(?:com|vn|org|net|edu|gov|io|co)\b", re.IGNORECASE
)
VIETNAMESE_UPPERCASE = (
    "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊ"
    "ÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
)
NAME_INITIAL_RE = re.compile(
    rf"(?<!\w)(?:[{VIETNAMESE_UPPERCASE}][^\W\d_'-]*\s+){{1,4}}"
    rf"[{VIETNAMESE_UPPERCASE}]\.(?=\s+[^\W\d_])",
    re.UNICODE,
)
SENTENCE_END_RE = re.compile(
    rf"[.!?…]+[\"'”’»\)\]\}}]*(?=\s+|$|[{VIETNAMESE_UPPERCASE}])"
)
CAPTION_OR_CREDIT_RE = re.compile(
    r"^(?:ảnh|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh)\s*[:\-–—]",
    re.IGNORECASE,
)
INLINE_PHOTO_CREDIT_RE = re.compile(r"\s[-–—]\s*Ảnh\s*:\s*", re.IGNORECASE)
BYLINE_OR_PROMO_RE = re.compile(
    r"^(?:tác giả|thực hiện|xuất bản bởi)\s*:|^xem tiếp bài\b",
    re.IGNORECASE,
)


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
                wait_seconds = self._reserve_shared(self.delay, penalty=False)
            else:
                now = time.monotonic()
                wait_seconds = max(0.0, self._next_request - now)
                self._next_request = max(now, self._next_request) + self.delay
        if wait_seconds > 0:
            time.sleep(wait_seconds)

    def penalize(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        if not seconds:
            return
        with self._lock:
            if self.shared_file is not None:
                self._reserve_shared(seconds, penalty=True)
            else:
                self._next_request = max(self._next_request, time.monotonic() + seconds)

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
                    reserved_until = reserved_at + seconds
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


def build_session(user_agent: str = USER_AGENT) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.7",
            "Referer": HOME_URL,
            "Connection": "keep-alive",
        }
    )
    adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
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


def normalize_official_url(raw_url: str, base_url: str = BASE_URL) -> str:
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
    if port not in {None, 80, 443} or host not in ALLOWED_HOSTS:
        raise CrawlError(f"URL ra ngoài hệ thống VOV: {url}")
    # HTTPS của VOV hiện có lớp kiểm tra JavaScript dành cho trình duyệt.
    # Endpoint HTTP công khai trả cùng HTML báo và không chuyển hướng, vì vậy
    # crawler chuẩn hóa về đây thay vì tìm cách vượt qua trang xác minh.
    return urlunsplit(("http", "vov.vn", parsed.path or "/", parsed.query, ""))


def fetch_html(
    session: requests.Session, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    normalized_url = normalize_official_url(url)
    last_error = ""
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            with session.get(
                normalized_url,
                timeout=(10, 45),
                allow_redirects=True,
                stream=True,
            ) as response:
                status = response.status_code
                final_url = normalize_official_url(response.url or normalized_url)
                if status in RETRY_STATUS_CODES and attempt + 1 < MAX_FETCH_ATTEMPTS:
                    retry_after = response.headers.get("Retry-After", "").strip()
                    try:
                        wait_seconds = float(retry_after)
                    except ValueError:
                        wait_seconds = float(min(2**attempt, 8))
                    if status == 429:
                        limiter.penalize(max(1.0, wait_seconds))
                    else:
                        time.sleep(wait_seconds + random.uniform(0.0, 0.25))
                    continue
                if status < 200 or status >= 300:
                    raise CrawlError(f"HTTP {status} khi tải {normalized_url}")
                content_type = response.headers.get("Content-Type", "")
                if content_type and not any(
                    item in content_type.lower() for item in ("html", "text/plain")
                ):
                    raise CrawlError(
                        f"Phản hồi không phải HTML ({content_type}): {normalized_url}"
                    )
                content_length = response.headers.get("Content-Length", "")
                if content_length.isdigit() and int(content_length) > MAX_HTML_SIZE:
                    raise CrawlError(
                        f"Trang lớn hơn {MAX_HTML_SIZE // 1024 // 1024} MB: {normalized_url}"
                    )
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_HTML_SIZE:
                        raise CrawlError(
                            f"Trang lớn hơn {MAX_HTML_SIZE // 1024 // 1024} MB: {normalized_url}"
                        )
                    chunks.append(chunk)
                content = b"".join(chunks)
                probe = content[:200_000].lower()
                if (
                    b"_jsc_ch_conf" in probe
                    or b"/_jsc_sbu/ws_sec_page.js" in probe
                    or b"<title>embed iframe</title>" in probe
                ):
                    raise CrawlError(
                        "VOV trả trang xác minh JavaScript thay vì nội dung thật."
                    )
                return content, final_url
        except (CrawlError, OSError, requests.RequestException) as exc:
            last_error = normalize_text(str(exc))
            if isinstance(exc, CrawlError) and last_error.startswith("HTTP "):
                raise
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise CrawlError(
                    f"Không tải được {normalized_url}: {last_error}"
                ) from exc
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
    raise CrawlError(f"Không tải được {normalized_url}: {last_error}")


def safe_name(value: str, fallback: str, max_length: int = 120) -> str:
    name = unicodedata.normalize("NFC", normalize_text(unquote(value)))
    name = INVALID_WINDOWS_CHARS_RE.sub("_", name).strip(" .")
    if not name or name.upper() in WINDOWS_RESERVED_NAMES:
        name = fallback
    return name[:max_length].rstrip(" .") or fallback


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


def article_id_from_url(url: str) -> str | None:
    match = ARTICLE_ID_RE.search(urlsplit(url).path)
    return match.group("article") if match else None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_official_url(raw_url, base_url)
    except CrawlError:
        return None
    if (urlsplit(url).hostname or "").lower() not in NEWS_HOSTS:
        return None
    article_id = article_id_from_url(url)
    if article_id is None:
        return None
    parsed = urlsplit(url)
    clean_url = urlunsplit(("http", "vov.vn", parsed.path, "", ""))
    return clean_url, article_id


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-{article_id}"
    raw_stem = re.sub(
        rf"-(?:post)?{re.escape(article_id)}$",
        "",
        raw_stem,
        flags=re.IGNORECASE,
    )
    stem = safe_name(raw_stem, "bai-bao", max_length=180 - len(suffix)).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = str(anchor.get("href", "")).strip()
    if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    try:
        url = normalize_official_url(href, base_url)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    if (parsed.hostname or "").lower() not in NEWS_HOSTS:
        return None
    path = parsed.path.rstrip("/") or "/"
    if path == "/" or article_id_from_url(url) is not None:
        return None
    if path.casefold().startswith(
        ("/en/", "/zh-", "/fr-", "/de-", "/id-", "/ja-", "/km-", "/ko-", "/lo-", "/es-", "/th-", "/ru-")
    ):
        return None
    name = normalize_text(anchor.get_text(" ", strip=True))
    if not name:
        return None
    clean_url = urlunsplit(("http", "vov.vn", path, "", ""))
    return Section(name=name, url=clean_url)


def _parse_navigation(homepage_html: bytes) -> list[MajorSection]:
    soup = BeautifulSoup(homepage_html, "html.parser")
    majors: list[MajorSection] = []
    seen_major_urls: set[str] = set()

    # Menu desktop chứa đầy đủ quan hệ cha-con, kể cả mục Đời sống.
    for item in soup.select(
        ".navbar-nav.justify-content-between.main-menu > .nav-item"
    ):
        anchor = item.select_one(":scope > a.nav-link[href]")
        if anchor is None:
            continue
        major = _section_from_anchor(anchor, HOME_URL)
        if major is None or major.url in seen_major_urls:
            continue
        children: list[Section] = []
        seen_child_urls: set[str] = set()
        for child_anchor in item.select(
            ":scope > .navbar-nav-sub > a[href]"
        ):
            child = _section_from_anchor(child_anchor, major.url)
            if child is None or child.url in seen_child_urls:
                continue
            children.append(child)
            seen_child_urls.add(child.url)
        majors.append(MajorSection(major.name, major.url, tuple(children)))
        seen_major_urls.add(major.url)

    # Thanh mobile hiện có thêm Người Việt nhưng lại thiếu Đời sống. Lấy hợp
    # hai thanh giúp crawler không bỏ sót mục lớn khi giao việc cho worker.
    for anchor in soup.select(
        ".menu-mobile-new > li.nav-item > a.nav-link[href]"
    ):
        major = _section_from_anchor(anchor, HOME_URL)
        if major is None or major.url in seen_major_urls:
            continue
        if urlsplit(major.url).path.casefold().startswith("/vov-plus"):
            continue
        majors.append(MajorSection(major.name, major.url))
        seen_major_urls.add(major.url)
    return majors


def _category_children(category_html: bytes, base_url: str) -> tuple[Section, ...]:
    soup = BeautifulSoup(category_html, "html.parser")
    children: list[Section] = []
    seen_urls: set[str] = set()
    for anchor in soup.select(".children-category a[href]"):
        child = _section_from_anchor(anchor, base_url)
        if child is None or child.url in seen_urls:
            continue
        children.append(child)
        seen_urls.add(child.url)
    return tuple(children)


def discover_navigation(
    session: requests.Session, limiter: RateLimiter
) -> list[MajorSection]:
    """Đọc menu VOV và bổ sung mục con cho mục chỉ xuất hiện trên mobile."""
    homepage_html, _ = fetch_html(session, HOME_URL, limiter)
    majors = _parse_navigation(homepage_html)
    if len(majors) < 12:
        raise CrawlError(
            "Thanh chuyên mục Báo điện tử VOV không còn đúng cấu trúc dự kiến "
            f"(chỉ đọc được {len(majors)} mục lớn)."
        )
    enriched: list[MajorSection] = []
    for major in majors:
        if major.subcategories:
            enriched.append(major)
            continue
        try:
            category_html, category_url = fetch_html(session, major.url, limiter)
            children = _category_children(category_html, category_url)
        except (CrawlError, OSError, requests.RequestException) as exc:
            print(
                f"Cảnh báo: chưa đọc được mục con của {major.name}: "
                f"{normalize_text(str(exc))}",
                file=sys.stderr,
            )
            children = ()
        enriched.append(MajorSection(major.name, major.url, children))
    return enriched


def sections_for_major(
    major: MajorSection, filters: list[str] | None = None
) -> list[Section]:
    # URL mục lớn là luồng tổng hợp chính thức của toàn mục. Đặt tên thư mục là
    # “Tất cả”, sau đó quét thêm từng mục con để không bỏ sót luồng nào.
    sections = [Section("Tất cả", major.url), *major.subcategories]
    return [section for section in sections if matches_filters(section.name, filters)]


def print_navigation(
    majors: list[MajorSection], filters: list[str] | None = None
) -> None:
    for major in majors:
        print(f"{major.name}\t{major.url}")
        for section in sections_for_major(major, filters):
            print(f"  - {section.name}\t{section.url}")


def _article_links_from_html(
    html: bytes, base_url: str, *, initial_page: bool
) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    _ = initial_page
    anchors = soup.select("a.vovvn-title[href]")
    if not anchors:
        anchors = soup.select("a[href]")
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for anchor in anchors:
        canonical = canonical_article_url(str(anchor.get("href", "")), base_url)
        if canonical is None:
            continue
        url, article_id = canonical
        if article_id in seen:
            continue
        seen.add(article_id)
        result.append((url, article_id))
    return result


def _next_listing_page_url(html: bytes, base_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.select(
        ".pager__item--next a[href], a.btn--read-more[href], "
        ".pagination a[rel='next'][href], a[rel='next'][href]"
    ):
        href = str(anchor.get("href", "")).strip()
        if not re.search(r"(?:^|[?&])page=\d+(?:&|$)", href, re.IGNORECASE):
            continue
        try:
            return normalize_official_url(href, base_url)
        except CrawlError:
            continue
    return None


def collect_section_articles(
    session: requests.Session,
    section: Section,
    *,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
    on_articles: Callable[[list[tuple[str, str]], int, int], None] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Quét URL mục rồi theo liên kết ``?page=N`` tới trang cuối."""
    collected: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    errors: list[str] = []
    previous_fingerprint: tuple[str, ...] | None = None

    try:
        initial_html, final_url = fetch_html(session, section.url, limiter)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return [], [f"{section.url}\t{normalize_text(str(exc))}"]

    def accept_page(
        html: bytes, base_url: str, page_number: int, *, initial: bool
    ) -> int:
        nonlocal previous_fingerprint
        raw_articles = _article_links_from_html(html, base_url, initial_page=initial)
        fingerprint = tuple(article_id for _, article_id in raw_articles)
        if fingerprint and fingerprint == previous_fingerprint:
            return -1
        if fingerprint:
            previous_fingerprint = fingerprint
        page_new: list[tuple[str, str]] = []
        for url, article_id in raw_articles:
            if article_id in seen_ids:
                continue
            seen_ids.add(article_id)
            page_new.append((url, article_id))
            collected.append((url, article_id))
            if max_articles and len(collected) >= max_articles:
                break
        if on_articles is not None and page_new:
            on_articles(page_new, page_number, len(collected))
        if on_progress is not None:
            on_progress(
                f"{section.name}: trang {page_number} | tìm {len(collected)} bài"
            )
        return len(page_new)

    first_count = accept_page(initial_html, final_url, 1, initial=True)
    if max_articles and len(collected) >= max_articles:
        return collected, errors
    if max_pages == 1 or first_count <= 0:
        return collected, errors
    next_url = _next_listing_page_url(initial_html, final_url)
    seen_page_urls = {final_url}
    page_number = 2
    while next_url is not None:
        if max_pages and page_number > max_pages:
            break
        if max_articles and len(collected) >= max_articles:
            break
        page_url = next_url
        if page_url in seen_page_urls:
            break
        seen_page_urls.add(page_url)
        try:
            page_html, page_final_url = fetch_html(session, page_url, limiter)
        except (CrawlError, OSError, requests.RequestException) as exc:
            errors.append(f"{page_url}\t{normalize_text(str(exc))}")
            break
        if not page_html.strip():
            if on_progress is not None:
                on_progress(
                    f"{section.name}: trang {page_number} rỗng | tìm {len(collected)} bài"
                )
            break
        new_count = accept_page(
            page_html, page_final_url, page_number, initial=False
        )
        if new_count <= 0:
            break
        next_url = _next_listing_page_url(page_html, page_final_url)
        page_number += 1
    return collected, errors


def _protect_dots(match: re.Match[str]) -> str:
    return match.group(0).replace(".", PROTECTED_DOT)


def split_vietnamese_sentences(text: str) -> list[str]:
    text = normalize_text(text)
    if not text:
        return []
    protected = ABBREVIATION_RE.sub(_protect_dots, text)
    protected = DOTTED_INITIALS_RE.sub(_protect_dots, protected)
    protected = NAME_INITIAL_RE.sub(_protect_dots, protected)
    protected = DOMAIN_RE.sub(_protect_dots, protected)
    protected = re.sub(r"(?<=\d)\.(?=\d)", PROTECTED_DOT, protected)
    protected = re.sub(
        rf"\b([{VIETNAMESE_UPPERCASE}])\.(?=\s*[{VIETNAMESE_UPPERCASE}])",
        lambda match: match.group(1) + PROTECTED_DOT,
        protected,
    )
    result: list[str] = []
    start = 0
    for match in SENTENCE_END_RE.finditer(protected):
        sentence = normalize_text(
            protected[start : match.end()].replace(PROTECTED_DOT, ".")
        )
        if sentence:
            result.append(sentence)
        start = match.end()
        while start < len(protected) and protected[start].isspace():
            start += 1
    tail = normalize_text(protected[start:].replace(PROTECTED_DOT, "."))
    if tail:
        result.append(tail)
    return result


def _news_json_ld(soup: BeautifulSoup) -> dict[str, object] | None:
    def find_article(value: object) -> dict[str, object] | None:
        if isinstance(value, dict):
            kind = value.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(item).casefold() in {"newsarticle", "article"} for item in kinds):
                return value
            if "@graph" in value:
                found = find_article(value["@graph"])
                if found is not None:
                    return found
            for child in value.values():
                if isinstance(child, (dict, list)):
                    found = find_article(child)
                    if found is not None:
                        return found
        elif isinstance(value, list):
            for child in value:
                found = find_article(child)
                if found is not None:
                    return found
        return None

    for script in soup.select("script[type='application/ld+json']"):
        raw = script.string or script.get_text()
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        found = find_article(payload)
        if found is not None:
            return found
    return None


def _metadata_text(payload: dict[str, object] | None, key: str) -> str:
    if payload is None:
        return ""
    value = payload.get(key)
    return normalize_text(value) if isinstance(value, str) else ""


def _author_names(payload: dict[str, object] | None) -> set[str]:
    names: set[str] = set()
    if payload is None:
        return names
    raw_authors = payload.get("author")
    authors = raw_authors if isinstance(raw_authors, list) else [raw_authors]
    for author in authors:
        if isinstance(author, str):
            value = normalize_text(author)
        elif isinstance(author, dict) and isinstance(author.get("name"), str):
            value = normalize_text(str(author["name"]))
        else:
            continue
        if value:
            names.add(value.casefold())
    return names


def _node_text(node: Tag | None) -> str:
    return normalize_text(node.get_text(" ", strip=True)) if node is not None else ""


def _first_meta_content(soup: BeautifulSoup, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = soup.select_one(selector)
        if node is not None:
            value = normalize_text(str(node.get("content", "")))
            if value:
                return value
    return ""


def _append_unique(blocks: list[str], value: str) -> None:
    value = normalize_text(value)
    if not value or CAPTION_OR_CREDIT_RE.match(value) or INLINE_PHOTO_CREDIT_RE.search(value):
        return
    folded = value.casefold()
    if all(existing.casefold() != folded for existing in blocks):
        blocks.append(value)


def _body_blocks(body: Tag) -> list[str]:
    clone_soup = BeautifulSoup(str(body), "html.parser")
    clone = clone_soup.find()
    if clone is None:
        return []
    for selector in MEDIA_SELECTORS + NOISE_SELECTORS:
        for node in clone.select(selector):
            node.decompose()
    result: list[str] = []
    for node in clone.select(TEXT_NODE_SELECTOR):
        if node.name in {"li", "th", "td", "blockquote"} and node.select_one(
            TEXT_NODE_SELECTOR
        ):
            continue
        value = _node_text(node)
        if (
            not value
            or CAPTION_OR_CREDIT_RE.match(value)
            or INLINE_PHOTO_CREDIT_RE.search(value)
        ):
            continue
        if not result or result[-1].casefold() != value.casefold():
            result.append(value)
    return result


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    payload = _news_json_ld(soup)
    author_markers = _author_names(payload)
    for node in soup.select(
        ".article-author, .article__author, .video__author, "
        ".infographic__author, .detail-author, .author, "
        ".node-content-audio .speed a, [data-role='author']"
    ):
        value = _node_text(node)
        if value:
            author_markers.add(value.casefold())

    title = _node_text(
        soup.select_one("h1.article-title")
        or soup.select_one(".video__title")
        or soup.select_one(".node-content-audio .node-body .content h1")
        or soup.select_one("h1")
    ) or _metadata_text(payload, "headline") or _first_meta_content(
        soup,
        ("meta[property='og:title']", "meta[name='twitter:title']"),
    )
    sapo = _node_text(
        soup.select_one(".article-summary")
        or soup.select_one(".video__summary")
        or soup.select_one(".node-content-audio .node-body .content p")
    )
    if not sapo:
        sapo = _metadata_text(payload, "description") or _first_meta_content(
            soup,
            ("meta[property='og:description']", "meta[name='description']"),
        )

    body = (
        soup.select_one(".article-content .text-long")
        or soup.select_one(".article-content")
        or soup.select_one("article.node--emagazine > .content")
        or soup.select_one(".node-content-audio .node-body .content")
    )

    # Báo thường đặt chữ ký tác giả trong đoạn căn phải cuối vùng nội dung.
    if body is not None:
        for node in body.select("p, div"):
            style = str(node.get("style", "")).replace(" ", "").casefold()
            classes = " ".join(str(item) for item in node.get("class", [])).casefold()
            if "text-align:right" in style or "author" in classes:
                value = _node_text(node)
                if value and len(value) <= 160:
                    author_markers.add(value.casefold())

    blocks: list[str] = []
    _append_unique(blocks, title)
    _append_unique(blocks, sapo)
    if body is not None:
        for block in _body_blocks(body):
            _append_unique(blocks, block)

    while blocks and (
        blocks[-1].casefold() in author_markers
        or BYLINE_OR_PROMO_RE.search(blocks[-1])
    ):
        blocks.pop()

    lines: list[str] = []
    for block in blocks:
        for sentence in split_vietnamese_sentences(block):
            folded = sentence.casefold()
            if (
                folded in author_markers
                or CAPTION_OR_CREDIT_RE.match(sentence)
                or INLINE_PHOTO_CREDIT_RE.search(sentence)
                or BYLINE_OR_PROMO_RE.search(sentence)
            ):
                continue
            if not lines or lines[-1].casefold() != folded:
                lines.append(sentence)
    if not lines:
        raise CrawlError(
            "Không còn văn bản sau khi bỏ ảnh, video, chú thích và tên tác giả."
        )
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
        if article_id_from_url(final_url) is None:
            raise CrawlError(f"Bài chuyển sang URL không phải bài VOV: {final_url}")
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
            "Tự đọc mục lớn/mục con của Báo điện tử VOV và tải bài thành "
            "TXT: mỗi câu một dòng, không dòng trắng, chú thích ảnh/video hay tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        "--output-dir",
        dest="output_root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo VOV)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục; 0 = đi theo phân trang tới trang cuối",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=0,
        help="Số bài tối đa mỗi mục con; 0 = không giới hạn",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Số bài tải đồng thời trong worker, từ 1 đến 32",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=20.0,
        help=(
            "Khoảng cách tối thiểu giữa request, mặc định 20 giây theo robots.txt VOV"
        ),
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
        help="Chỉ in cây chuyên mục rồi thoát",
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0:
        raise CrawlError("--pages không được âm; dùng 0 để quét đến hết.")
    if args.max_articles < 0:
        raise CrawlError("--max-articles không được âm.")
    if not 1 <= args.workers <= 32:
        raise CrawlError("--workers phải từ 1 đến 32.")
    if not math.isfinite(args.delay) or args.delay < 0:
        raise CrawlError("--delay phải là số hữu hạn không âm.")
    assigned_name = bool(args.assigned_major_name)
    assigned_url = bool(args.assigned_major_url)
    if assigned_name != assigned_url:
        raise CrawlError(
            "--assigned-major-name và --assigned-major-url phải đi cùng nhau."
        )
    if assigned_name and args.major:
        raise CrawlError("Không dùng --major cùng mục đã gán cho worker.")
    names = args.assigned_subcategory_name or []
    urls = args.assigned_subcategory_url or []
    if len(names) != len(urls):
        raise CrawlError("Số tên và URL mục con được gán phải bằng nhau.")
    if names and not assigned_name:
        raise CrawlError("Mục con được gán phải đi cùng mục lớn được gán.")


def crawl(args: argparse.Namespace) -> int:
    validate_args(args)
    if args.error_log is not None:
        try:
            args.error_log.resolve().unlink(missing_ok=True)
        except OSError as exc:
            print(f"Cảnh báo: không thể xóa log lỗi cũ: {exc}", file=sys.stderr)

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
                    f"Cảnh báo: không thể cập nhật tiến trình worker: {exc}",
                    file=sys.stderr,
                )
                status_warning_emitted = True

    publish_status("Đang khởi động", force=True)
    limiter = RateLimiter(args.delay, shared_file=args.shared_rate_file)
    main_session = build_session()
    try:
        if args.assigned_major_name and args.assigned_major_url:
            assigned_subcategories = tuple(
                Section(normalize_text(name), normalize_official_url(url))
                for name, url in zip(
                    args.assigned_subcategory_name or [],
                    args.assigned_subcategory_url or [],
                    strict=True,
                )
            )
            majors = [
                MajorSection(
                    normalize_text(args.assigned_major_name),
                    normalize_official_url(args.assigned_major_url),
                    assigned_subcategories,
                )
            ]
            print(
                f"Đang xử lý mục được giao: {majors[0].name} "
                f"({len(sections_for_major(majors[0], args.subcategory))} mục con)",
                flush=True,
            )
        else:
            print(
                "Đang đọc menu mục lớn/mục con trên VOV...",
                flush=True,
            )
            discovered = discover_navigation(main_session, limiter)
            if args.major_exact and args.major:
                exact_names = {fold_for_match(name) for name in args.major}
                majors = [
                    major
                    for major in discovered
                    if fold_for_match(major.name) in exact_names
                ]
            else:
                majors = [
                    major
                    for major in discovered
                    if matches_filters(major.name, args.major)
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

        def download_status() -> str:
            return (
                f"xử lý {completed_articles}/{submitted_articles} | lưu {saved_files} | "
                f"bỏ qua {skipped_files} | đang tải/chờ {len(pending)} | "
                f"lỗi bài {failed_articles}"
            )

        def record_completed(future: Future[ArticleResult]) -> None:
            nonlocal completed_articles, failed_articles, saved_files, skipped_files
            job = pending.pop(future)
            completed_articles += 1
            try:
                result = future.result()
            except Exception as exc:  # bảo vệ vòng crawl trước lỗi ngoài dự kiến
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
            publish_status(f"{message} | {download_status()}")

        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            for major in majors:
                major_folder = output_root / safe_name(major.name, "Mục khác")
                sections = sections_for_major(major, args.subcategory)
                print(f"[{major.name}] Có {len(sections)} mục con cần quét.", flush=True)
                for section_index, section in enumerate(sections, start=1):
                    folder = major_folder / safe_name(section.name, "Mục khác")
                    folder.mkdir(parents=True, exist_ok=True)
                    publish_status(
                        f"{section.name}: bắt đầu {section_index}/{len(sections)} | "
                        f"{download_status()}",
                        force=True,
                    )
                    print(
                        f"[{major.name} > {section.name}] Quét và tải song song...",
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
                                publish_status(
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
                    summary = (
                        f"{section.name}: quét xong {len(section_articles)} bài "
                        f"({section_index}/{len(sections)}) | {download_status()}"
                    )
                    publish_status(summary, force=True)
                    print(f"  {summary}", flush=True)

            while pending:
                harvest_completed(block=True)
                publish_status(f"Hoàn tất hàng tải | {download_status()}")

        if not submitted_articles:
            raise CrawlError("Không tìm thấy bài báo nào trong các mục đã chọn.")

        if errors:
            error_log = (
                args.error_log.resolve()
                if args.error_log is not None
                else output_root / "_crawl_errors.txt"
            )
            write_text_atomic(
                error_log,
                "\n".join(normalize_text(item) for item in errors) + "\n",
            )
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
    finally:
        main_session.close()


def cleanup_python_cache() -> None:
    """Chỉ xóa bytecode thuộc crawler VOV, không chạm crawler báo khác."""
    if os.environ.get("VOV_SKIP_CACHE_CLEANUP") == "1":
        return
    base_dir = Path(__file__).resolve().parent
    cache_dir = base_dir / "__pycache__"
    if cache_dir.is_dir():
        try:
            for pattern in ("vov_to_txt.*.pyc", "vov_parallel.*.pyc"):
                for item in cache_dir.glob(pattern):
                    item.unlink(missing_ok=True)
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa hết cache VOV: {normalize_text(str(exc))}",
                file=sys.stderr,
            )
    workers_cache = base_dir / "vov_workers" / "__pycache__"
    if workers_cache.is_dir():
        try:
            for item in workers_cache.glob("*.pyc"):
                item.unlink(missing_ok=True)
            if not any(workers_cache.iterdir()):
                workers_cache.rmdir()
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa cache worker VOV: {normalize_text(str(exc))}",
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
