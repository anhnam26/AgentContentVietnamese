"""Tải bài viết từ baotintuc.vn thành TXT, có checkpoint để chạy tiếp.

Mỗi câu được ghi trên một dòng; ảnh, video, chú thích ảnh và tên tác giả
không được đưa vào kết quả. File này có thể chạy độc lập hoặc được gọi bởi
baotintuc_parallel.py/baotintuc_workers/*.py.
"""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import unicodedata
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag
import requests
from requests.adapters import HTTPAdapter

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


sys.dont_write_bytecode = True

HOME_URL = "https://baotintuc.vn/"
BASE_URL = HOME_URL
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_ROOT = SCRIPT_DIR / "Báo Tin Tức"
DEFAULT_CHECKPOINT_FILE = (
    SCRIPT_DIR / "baotintuc_workers" / "checkpoints" / "baotintuc.json"
)
ALLOWED_HOSTS = {"baotintuc.vn", "www.baotintuc.vn"}
ARTICLE_ID_RE = re.compile(r"-(?P<article>\d{14,20})\.htm$", re.IGNORECASE)
PAGE_RE = re.compile(r"/trang-(?P<page>\d+)\.htm$", re.IGNORECASE)
SPECIAL_CATEGORY_PATHS = {
    "/anh.htm": "/anh-483ct0.htm",
    "/infographics.htm": "/infographics-543ct0.htm",
    "/emagazine.htm": "/megastory-594ct0.htm",
}
MAX_HTML_SIZE = 24 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 5
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
CHECKPOINT_VERSION = 1
STATUS_UPDATE_INTERVAL = 0.20

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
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
    "iframe",
    "source",
    "canvas",
    "svg",
    ".photo",
    ".image",
    ".video",
    ".audio",
    ".caption",
    ".PhotoCMS_Caption",
    "[type='Photo']",
    "[data-type='photo']",
    "[data-type='video']",
)

NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "form",
    "button",
    ".author",
    ".related",
    ".relation",
    ".social",
    ".share",
    ".advertisement",
    ".ads",
)

TEXT_NODE_SELECTOR = "p, h2, h3, h4, li, blockquote"
CAPTION_OR_CREDIT_RE = re.compile(
    r"^\(?\s*(?:ảnh|photo|video|clip|đồ\s*họa|infographic|chú\s*thích|"
    r"nguồn(?:\s+hình)?\s*ảnh)\s*[:\-–—]",
    re.IGNORECASE,
)
BYLINE_OR_SOURCE_RE = re.compile(
    r"^\(?\s*(?:tác\s*giả|nguồn|theo)\s*[:\-–—]", re.IGNORECASE
)
INLINE_PHOTO_CREDIT_RE = re.compile(
    r"(?:\s[-–—]\s*|\()\s*(?:Ảnh|Photo)\s*:\s*", re.IGNORECASE
)

PROTECTED_DOT = "\uE000"
ABBREVIATION_RE = re.compile(
    r"\b(?:TS|PGS|GS|ThS|BS|PGĐ|GĐ|TP|TPHCM|TP\.HCM|UBND|HĐND|TTXVN|"
    r"CHXHCN|NXB|QH|NQ|NĐ|PGS\.TS|GS\.TS)\.",
    re.IGNORECASE,
)
DOTTED_INITIALS_RE = re.compile(r"(?<!\w)(?:[A-ZĐ]\.){2,}", re.UNICODE)
VIETNAMESE_UPPERCASE = (
    "AĂÂBCDĐEÊGHIKLMNOÔƠPQRSTUƯVXY"
    "ÀÁẢÃẠẰẮẲẴẶẦẤẨẪẬÈÉẺẼẸỀẾỂỄỆÌÍỈĨỊ"
    "ÒÓỎÕỌỒỐỔỖỘỜỚỞỠỢÙÚỦŨỤỪỨỬỮỰỲÝỶỸỴ"
)
SENTENCE_END_RE = re.compile(
    rf"[.!?…]+[\"'”’»\)\]\}}]*(?=\s+|$|[{VIETNAMESE_UPPERCASE}])"
)


class CrawlError(RuntimeError):
    """Lỗi crawler có thể hiển thị trực tiếp."""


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
    article_id: str
    url: str
    saved_files: int = 0
    skipped_files: int = 0
    error: str = ""


class RateLimiter:
    """Giãn request; file khóa cho phép áp dụng giới hạn chung nhiều process."""

    def __init__(self, delay: float, shared_file: Path | None = None) -> None:
        self.delay = max(0.0, delay)
        self.shared_file = shared_file.resolve() if shared_file else None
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
                    wait_seconds = 0.0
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


def normalize_text(value: str) -> str:
    value = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()
    value = re.sub(r"\s+([,.;:!?%…\)\]\}”’])", r"\1", value)
    value = re.sub(r"([\(\[\{“‘])\s+", r"\1", value)
    return value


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


_thread_local = threading.local()


def worker_session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = build_session()
        _thread_local.session = session
    return session


def normalize_official_url(raw_url: str, base_url: str = BASE_URL) -> str:
    url = urldefrag(urljoin(base_url, raw_url.strip())).url
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in ALLOWED_HOSTS:
        raise CrawlError(f"URL ngoài miền baotintuc.vn: {url}")
    path = parsed.path or "/"
    return urlunsplit(("https", "baotintuc.vn", path, parsed.query, ""))


def fetch_html(
    session: requests.Session, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    last_error: Exception | None = None
    for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
        limiter.wait()
        try:
            response = session.get(url, timeout=(12, 35), allow_redirects=True)
            if response.status_code in RETRY_STATUS_CODES:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    penalty = max(float(retry_after), 1.5 * attempt)
                except ValueError:
                    penalty = 1.5 * attempt
                limiter.penalize(min(penalty, 30.0))
                last_error = CrawlError(f"HTTP {response.status_code}: {url}")
                continue
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").lower()
            if content_type and "html" not in content_type and "xhtml" not in content_type:
                raise CrawlError(f"Không phải HTML ({content_type}): {url}")
            if len(response.content) > MAX_HTML_SIZE:
                raise CrawlError(f"Trang HTML vượt quá {MAX_HTML_SIZE} byte: {url}")
            final_url = normalize_official_url(response.url, url)
            lowered = response.content[:10000].lower()
            if b"captcha" in lowered or b"cf-chl-" in lowered:
                raise CrawlError("Báo Tin Tức trả về trang xác minh/chặn tự động.")
            return response.content, final_url
        except (requests.RequestException, CrawlError, OSError) as exc:
            last_error = exc
            if attempt < MAX_FETCH_ATTEMPTS:
                time.sleep(min(0.6 * (2 ** (attempt - 1)), 6.0))
    raise CrawlError(normalize_text(str(last_error or "Không tải được trang.")))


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
    folded = fold_for_match(name)
    return any(fold_for_match(item) in folded for item in filters)


def article_id_from_url(url: str) -> str | None:
    match = ARTICLE_ID_RE.search(urlsplit(url).path)
    return match.group("article") if match else None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_official_url(raw_url, base_url)
    except CrawlError:
        return None
    article_id = article_id_from_url(url)
    if article_id is None:
        return None
    parsed = urlsplit(url)
    clean = urlunsplit(("https", "baotintuc.vn", parsed.path, "", ""))
    return clean, article_id


def is_category_url(raw_url: str, base_url: str) -> bool:
    try:
        url = normalize_official_url(raw_url, base_url)
    except CrawlError:
        return False
    path = urlsplit(url).path.lower()
    return path.endswith(".htm") and article_id_from_url(url) is None


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-{article_id}"
    raw_stem = re.sub(re.escape(suffix) + r"$", "", raw_stem, flags=re.IGNORECASE)
    stem = safe_name(raw_stem, "bai-bao", max_length=180 - len(suffix)).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = normalize_text(str(anchor.get("href", "")))
    name = normalize_text(anchor.get_text(" ", strip=True))
    if not href or not name or not is_category_url(href, base_url):
        return None
    url = normalize_official_url(href, base_url)
    parsed = urlsplit(url)
    replacement = SPECIAL_CATEGORY_PATHS.get(parsed.path.lower())
    if replacement:
        url = urlunsplit(("https", "baotintuc.vn", replacement, "", ""))
    return Section(name, url)


def _parse_top_navigation(html: bytes) -> list[MajorSection]:
    soup = BeautifulSoup(html, "html.parser")
    menus = soup.select("ul.list-navbar")
    if not menus:
        return []
    menu = max(menus, key=lambda node: len(node.select("a[href]")))
    majors: list[MajorSection] = []
    seen: set[str] = set()
    for item in menu.find_all("li", recursive=False):
        direct_anchor = item.find("a", href=True, recursive=False)
        direct = (
            _section_from_anchor(direct_anchor, HOME_URL)
            if isinstance(direct_anchor, Tag)
            else None
        )
        if direct is not None:
            children: list[Section] = []
            child_seen = {direct.url}
            for anchor in item.select("ul.droplist-info a[href]"):
                child = _section_from_anchor(anchor, direct.url)
                if child is None or child.url in child_seen:
                    continue
                child_seen.add(child.url)
                children.append(child)
            if direct.url not in seen:
                majors.append(MajorSection(direct.name, direct.url, tuple(children)))
                seen.add(direct.url)
            continue

        # Nút ba gạch không có tên; các liên kết trong đó là mục lớn độc lập.
        for anchor in item.select("a[href]"):
            promoted = _section_from_anchor(anchor, HOME_URL)
            if promoted is None or promoted.url in seen:
                continue
            majors.append(MajorSection(promoted.name, promoted.url))
            seen.add(promoted.url)
    return majors


def _subcategories_from_page(html: bytes, major_url: str) -> tuple[Section, ...]:
    soup = BeautifulSoup(html, "html.parser")
    result: list[Section] = []
    seen = {major_url}
    for anchor in soup.select("ul.threadbar_list a[href]"):
        section = _section_from_anchor(anchor, major_url)
        if section is None or section.url in seen:
            continue
        seen.add(section.url)
        result.append(section)
    return tuple(result)


def discover_navigation(
    session: requests.Session,
    limiter: RateLimiter,
    *,
    discover_page_subcategories: bool = True,
) -> list[MajorSection]:
    home_html, _ = fetch_html(session, HOME_URL, limiter)
    majors = _parse_top_navigation(home_html)
    if len(majors) < 18:
        raise CrawlError(
            "Thanh chuyên mục Báo Tin Tức không còn đúng cấu trúc dự kiến "
            f"(chỉ đọc được {len(majors)} mục lớn)."
        )
    if not discover_page_subcategories:
        return majors

    def enrich(major: MajorSection) -> MajorSection:
        try:
            html, _ = fetch_html(worker_session(), major.url, limiter)
            page_children = _subcategories_from_page(html, major.url)
        except (CrawlError, OSError, requests.RequestException):
            page_children = ()
        children: list[Section] = []
        seen_urls: set[str] = set()
        for child in (*major.subcategories, *page_children):
            if child.url not in seen_urls:
                seen_urls.add(child.url)
                children.append(child)
        return MajorSection(major.name, major.url, tuple(children))

    with ThreadPoolExecutor(max_workers=min(8, len(majors))) as executor:
        return list(executor.map(enrich, majors))


def sections_for_major(
    major: MajorSection, filters: list[str] | None = None
) -> list[Section]:
    sections = [Section("Tất cả", major.url), *major.subcategories]
    return [section for section in sections if matches_filters(section.name, filters)]


def print_navigation(
    majors: list[MajorSection], filters: list[str] | None = None
) -> None:
    for major in majors:
        print(f"{major.name}\t{major.url}")
        for section in sections_for_major(major, filters):
            print(f"  - {section.name}\t{section.url}")


def article_links_from_html(
    html: bytes, base_url: str, section_url: str
) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one(".lcb-left") or soup.select_one(".box690")
    if root is None:
        root = soup.select_one(".list-content") or soup
    anchors = root.select("a.title[href]") or root.select("a[href]")
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for anchor in anchors:
        parsed = canonical_article_url(str(anchor.get("href", "")), base_url)
        if parsed is None:
            continue
        url, article_id = parsed
        if article_id in seen:
            continue
        seen.add(article_id)
        result.append((url, article_id))
    return result


def page_number(url: str) -> int:
    match = PAGE_RE.search(urlsplit(url).path)
    return int(match.group("page")) if match else 1


def next_page_url(html: bytes, base_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    current = page_number(base_url)
    candidates: list[tuple[int, str]] = []
    for anchor in soup.select("ul.list-pagination a[href]"):
        try:
            candidate = normalize_official_url(str(anchor.get("href", "")), base_url)
        except CrawlError:
            continue
        page = page_number(candidate)
        if page > current:
            candidates.append((page, candidate))
    return min(candidates, default=(0, ""))[1] or None


def _protect_dots(match: re.Match[str]) -> str:
    return match.group(0).replace(".", PROTECTED_DOT)


def split_vietnamese_sentences(text: str) -> list[str]:
    text = normalize_text(text)
    if not text:
        return []
    protected = ABBREVIATION_RE.sub(_protect_dots, text)
    protected = DOTTED_INITIALS_RE.sub(_protect_dots, protected)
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


def _node_text(node: Tag | None) -> str:
    return normalize_text(node.get_text(" ", strip=True)) if node is not None else ""


def _meta_content(soup: BeautifulSoup, *, prop: str = "", name: str = "") -> str:
    selector = f'meta[property="{prop}"]' if prop else f'meta[name="{name}"]'
    node = soup.select_one(selector)
    return normalize_text(str(node.get("content", ""))) if node else ""


def _body_blocks(body: Tag) -> list[str]:
    clone_soup = BeautifulSoup(str(body), "html.parser")
    clone = clone_soup.find()
    if clone is None:
        return []
    for selector in (*MEDIA_SELECTORS, *NOISE_SELECTORS):
        for node in clone.select(selector):
            node.decompose()
    result: list[str] = []
    for node in clone.select(TEXT_NODE_SELECTOR):
        if node.name in {"li", "blockquote"} and node.select_one(TEXT_NODE_SELECTOR):
            continue
        value = _node_text(node)
        if (
            not value
            or CAPTION_OR_CREDIT_RE.match(value)
            or BYLINE_OR_SOURCE_RE.match(value)
            or INLINE_PHOTO_CREDIT_RE.search(value)
        ):
            continue
        if not result or result[-1].casefold() != value.casefold():
            result.append(value)
    return result


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    title = _node_text(soup.select_one("h1.detail-title"))
    if not title:
        title = _meta_content(soup, prop="og:title")
    if not title:
        raise CrawlError("Trang không phải bài viết hợp lệ của Báo Tin Tức.")
    sapo = _node_text(soup.select_one(".sapo"))
    if not sapo:
        sapo = _meta_content(soup, prop="og:description") or _meta_content(
            soup, name="description"
        )
    body = soup.select_one(".contents") or soup.select_one(".mg-content")
    if body is None:
        raise CrawlError("Không tìm thấy phần nội dung bài viết.")

    author_markers: set[str] = set()
    for node in soup.select(".author, [rel='author'], [data-role='author']"):
        author = _node_text(node)
        if author:
            author_markers.add(author.casefold())

    blocks: list[str] = []
    for value in (title, sapo, *_body_blocks(body)):
        value = normalize_text(value)
        if value and all(existing.casefold() != value.casefold() for existing in blocks):
            blocks.append(value)
    while blocks and (
        blocks[-1].casefold() in author_markers
        or BYLINE_OR_SOURCE_RE.match(blocks[-1])
    ):
        blocks.pop()

    lines: list[str] = []
    for block in blocks:
        for sentence in split_vietnamese_sentences(block):
            folded = sentence.casefold()
            if (
                folded in author_markers
                or CAPTION_OR_CREDIT_RE.match(sentence)
                or BYLINE_OR_SOURCE_RE.match(sentence)
                or INLINE_PHOTO_CREDIT_RE.search(sentence)
            ):
                continue
            if not lines or lines[-1].casefold() != folded:
                lines.append(sentence)
    if not lines:
        raise CrawlError(
            "Không còn văn bản sau khi bỏ ảnh, video, chú thích và tên tác giả."
        )
    return lines


def _is_transient_windows_file_error(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in {
        5,
        32,
        33,
    }


def write_text_atomic(path: Path, text: str) -> None:
    """Ghi atomic và thử lại nếu Windows/antivirus tạm khóa file đích."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    )
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(text)
            output_file.flush()
            os.fsync(output_file.fileno())
        for attempt in range(8):
            try:
                os.replace(temp_path, path)
                return
            except OSError as exc:
                if not _is_transient_windows_file_error(exc) or attempt == 7:
                    raise
                time.sleep(min(0.05 * (2**attempt), 1.0))
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def existing_text_is_conforming(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False
    return bool(lines) and all(
        line
        and line == line.strip()
        and not CAPTION_OR_CREDIT_RE.match(line)
        and not BYLINE_OR_SOURCE_RE.match(line)
        for line in lines
    )


class CheckpointStore:
    """Checkpoint riêng từng worker; ghi theo lô để tránh khóa file quá dày."""

    def __init__(self, path: Path, output_root: Path, *, reset: bool = False) -> None:
        self.path = path.resolve()
        self.output_root = output_root.resolve()
        if reset:
            self.path.unlink(missing_ok=True)
        self.data = self._load()

    def _new_data(self) -> dict[str, object]:
        return {
            "version": CHECKPOINT_VERSION,
            "output_root": str(self.output_root),
            "updated_at": int(time.time()),
            "sections": {},
        }

    def _load(self) -> dict[str, object]:
        if not self.path.is_file():
            return self._new_data()
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CrawlError(
                f"Checkpoint bị hỏng: {self.path}. Dùng --reset-checkpoint để tạo lại."
            ) from exc
        if not isinstance(loaded, dict) or loaded.get("version") != CHECKPOINT_VERSION:
            raise CrawlError(
                f"Checkpoint không đúng phiên bản: {self.path}. "
                "Dùng --reset-checkpoint để tạo lại."
            )
        saved_root = str(loaded.get("output_root") or "")
        if os.path.normcase(saved_root) != os.path.normcase(str(self.output_root)):
            raise CrawlError(
                "Checkpoint thuộc thư mục đầu ra khác. Hãy dùng --reset-checkpoint."
            )
        if not isinstance(loaded.get("sections"), dict):
            loaded["sections"] = {}
        return loaded

    def section_state(self, section: Section) -> dict[str, object]:
        sections = self.data.setdefault("sections", {})
        assert isinstance(sections, dict)
        raw = sections.get(section.url)
        if not isinstance(raw, dict):
            raw = {
                "name": section.name,
                "cursor_url": section.url,
                "complete": False,
                "pending": {},
                "page_fingerprints": [],
                "pages_completed": 0,
            }
            sections[section.url] = raw
        raw["name"] = section.name
        if not isinstance(raw.get("pending"), dict):
            raw["pending"] = {}
        if not isinstance(raw.get("page_fingerprints"), list):
            raw["page_fingerprints"] = []
        return raw

    def save(self) -> None:
        self.data["updated_at"] = int(time.time())
        payload = json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        write_text_atomic(self.path, payload)


def download_article_job(
    job: ArticleJob, overwrite: bool, limiter: RateLimiter
) -> ArticleResult:
    if not overwrite and existing_text_is_conforming(job.target):
        return ArticleResult(job.article_id, job.url, skipped_files=1)
    try:
        html, _ = fetch_html(worker_session(), job.url, limiter)
        lines = extract_article_lines(html)
        content = "\n".join(line for line in lines if line.strip()) + "\n"
        if "\n\n" in content:
            raise CrawlError("Bộ tách câu tạo ra dòng trắng ngoài ý muốn.")
        write_text_atomic(job.target, content)
        return ArticleResult(job.article_id, job.url, saved_files=1)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return ArticleResult(job.article_id, job.url, error=normalize_text(str(exc)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự đọc mục lớn/mục con của Báo Tin Tức và tải bài thành TXT, "
            "có checkpoint để chạy tiếp sau khi dừng."
        )
    )
    parser.add_argument("-o", "--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--checkpoint-file", type=Path, default=DEFAULT_CHECKPOINT_FILE
    )
    parser.add_argument("--reset-checkpoint", action="store_true")
    parser.add_argument("--pages", type=int, default=0, help="0 = quét đến hết")
    parser.add_argument("--max-articles", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--shared-rate-file", type=Path)
    parser.add_argument("--major", action="append")
    parser.add_argument("--major-exact", action="store_true")
    parser.add_argument("--assigned-major-name")
    parser.add_argument("--assigned-major-url")
    parser.add_argument("--assigned-subcategory-name", action="append")
    parser.add_argument("--assigned-subcategory-url", action="append")
    parser.add_argument("--subcategory", action="append")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--error-log", type=Path)
    parser.add_argument("--status-file", type=Path)
    parser.add_argument("--list-sections", action="store_true")
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0 or args.max_articles < 0:
        raise CrawlError("--pages và --max-articles không được âm.")
    if not 1 <= args.workers <= 24:
        raise CrawlError("--workers phải từ 1 đến 24.")
    if not math.isfinite(args.delay) or args.delay < 0:
        raise CrawlError("--delay phải là số hữu hạn không âm.")
    if bool(args.assigned_major_name) != bool(args.assigned_major_url):
        raise CrawlError("Tên và URL mục lớn được gán phải đi cùng nhau.")
    names = args.assigned_subcategory_name or []
    urls = args.assigned_subcategory_url or []
    if len(names) != len(urls):
        raise CrawlError("Số tên và URL mục con được gán phải bằng nhau.")


def crawl(args: argparse.Namespace) -> int:
    validate_args(args)
    status_file = args.status_file.resolve() if args.status_file else None
    last_status_write = 0.0
    status_warning_emitted = False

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
                print(f"Cảnh báo: không cập nhật được tiến trình: {exc}", file=sys.stderr)
                status_warning_emitted = True

    limiter = RateLimiter(args.delay, args.shared_rate_file)
    session = build_session()
    try:
        if args.assigned_major_name and args.assigned_major_url:
            children = tuple(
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
                    children,
                )
            ]
        else:
            print("Đang đọc toàn bộ menu Báo Tin Tức...", flush=True)
            discovered = discover_navigation(session, limiter)
            if args.major_exact and args.major:
                exact = {fold_for_match(item) for item in args.major}
                majors = [m for m in discovered if fold_for_match(m.name) in exact]
            else:
                majors = [m for m in discovered if matches_filters(m.name, args.major)]
        if not majors:
            raise CrawlError("Không có mục lớn nào khớp bộ lọc.")
        if args.list_sections:
            print_navigation(majors, args.subcategory)
            return 0

        output_root = args.output_root.resolve()
        output_root.mkdir(parents=True, exist_ok=True)
        checkpoint = CheckpointStore(
            args.checkpoint_file,
            output_root,
            reset=args.reset_checkpoint or args.overwrite,
        )
        checkpoint.save()
        errors: list[str] = []
        saved_files = skipped_files = failed_articles = completed_articles = 0
        discovered_articles = pages_completed_this_run = 0

        def process_jobs(
            executor: ThreadPoolExecutor,
            jobs: list[ArticleJob],
            state: dict[str, object],
            label: str,
        ) -> None:
            nonlocal saved_files, skipped_files, failed_articles, completed_articles
            pending = state["pending"]
            assert isinstance(pending, dict)
            futures: dict[Future[ArticleResult], ArticleJob] = {
                executor.submit(download_article_job, job, args.overwrite, limiter): job
                for job in jobs
            }
            for future in as_completed(futures):
                job = futures[future]
                completed_articles += 1
                try:
                    result = future.result()
                except Exception as exc:  # giữ worker sống và giữ job trong pending
                    failed_articles += 1
                    errors.append(f"{job.url}\t{normalize_text(str(exc))}")
                else:
                    saved_files += result.saved_files
                    skipped_files += result.skipped_files
                    if result.error:
                        failed_articles += 1
                        errors.append(f"{result.url}\t{result.error}")
                    else:
                        pending.pop(result.article_id, None)
                publish_status(
                    f"{label} | xử lý {completed_articles} | lưu {saved_files} | "
                    f"bỏ qua {skipped_files} | lỗi {failed_articles}"
                )
            # Chỉ ghi checkpoint sau cả lô. Nếu bị dừng giữa lô, các job đã có
            # sẵn trong pending; lần chạy sau TXT đã tải được sẽ tự động bỏ qua.
            checkpoint.save()

        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            for major in majors:
                sections = sections_for_major(major, args.subcategory)
                major_folder = output_root / safe_name(major.name, "Mục khác")
                print(f"[{major.name}] Có {len(sections)} luồng cần xử lý.", flush=True)
                for section_index, section in enumerate(sections, start=1):
                    folder = major_folder / safe_name(section.name, "Mục khác")
                    folder.mkdir(parents=True, exist_ok=True)
                    state = checkpoint.section_state(section)
                    pending = state["pending"]
                    assert isinstance(pending, dict)
                    publish_status(
                        f"{section.name}: khôi phục checkpoint "
                        f"({section_index}/{len(sections)})",
                        force=True,
                    )

                    if pending:
                        retry_jobs = [
                            ArticleJob(
                                article_id,
                                raw_url,
                                folder / article_filename(raw_url, article_id),
                            )
                            for article_id, raw_url in list(pending.items())
                            if isinstance(article_id, str) and isinstance(raw_url, str)
                        ]
                        if retry_jobs:
                            print(
                                f"[{major.name} > {section.name}] Tải lại "
                                f"{len(retry_jobs)} bài dang dở từ checkpoint.",
                                flush=True,
                            )
                            process_jobs(executor, retry_jobs, state, section.name)

                    if bool(state.get("complete")):
                        print(
                            f"[{major.name} > {section.name}] Đã quét xong; "
                            f"còn {len(pending)} bài lỗi chờ lần sau.",
                            flush=True,
                        )
                        continue

                    cursor = normalize_text(str(state.get("cursor_url") or section.url))
                    pages_this_section = 0
                    found_this_section = 0
                    while cursor:
                        if args.pages and pages_this_section >= args.pages:
                            break
                        if args.max_articles and found_this_section >= args.max_articles:
                            break
                        requested_url = normalize_official_url(cursor, section.url)
                        display_page = page_number(requested_url)
                        publish_status(
                            f"{section.name}: đang quét trang {display_page} | "
                            f"đã lưu {saved_files}",
                            force=True,
                        )
                        try:
                            html, final_url = fetch_html(session, requested_url, limiter)
                        except (CrawlError, OSError, requests.RequestException) as exc:
                            errors.append(f"{requested_url}\t{normalize_text(str(exc))}")
                            break
                        if display_page > 1 and page_number(final_url) == 1:
                            state["complete"] = True
                            state["cursor_url"] = ""
                            checkpoint.save()
                            break

                        articles = article_links_from_html(html, final_url, section.url)
                        fingerprint = hashlib.sha256(
                            "|".join(article_id for _, article_id in articles).encode("ascii")
                        ).hexdigest()
                        fingerprints = state["page_fingerprints"]
                        assert isinstance(fingerprints, list)
                        if articles and fingerprint in fingerprints:
                            state["complete"] = True
                            state["cursor_url"] = ""
                            checkpoint.save()
                            break
                        following = next_page_url(html, final_url)
                        if not articles:
                            if following:
                                errors.append(
                                    f"{requested_url}\tTrang có nút tiếp nhưng không đọc được bài."
                                )
                            else:
                                state["complete"] = True
                                state["cursor_url"] = ""
                                checkpoint.save()
                            break

                        missing = [
                            (url, article_id)
                            for url, article_id in articles
                            if not existing_text_is_conforming(
                                folder / article_filename(url, article_id)
                            )
                        ]
                        if args.max_articles:
                            remaining = args.max_articles - found_this_section
                            page_truncated = len(missing) > remaining
                            articles_to_process = missing[:remaining]
                        else:
                            page_truncated = False
                            articles_to_process = articles
                        found_this_section += len(articles_to_process)
                        discovered_articles += len(articles_to_process)

                        for url, article_id in articles_to_process:
                            pending[article_id] = url
                        # Đây là checkpoint quan trọng nhất: lưu danh sách bài của
                        # trang trước khi tải để chịu được Ctrl+C hoặc tắt máy.
                        checkpoint.save()
                        jobs = [
                            ArticleJob(
                                article_id,
                                url,
                                folder / article_filename(url, article_id),
                            )
                            for url, article_id in articles_to_process
                        ]
                        if jobs:
                            process_jobs(
                                executor,
                                jobs,
                                state,
                                f"{section.name}: trang {display_page}",
                            )

                        if page_truncated:
                            state["cursor_url"] = requested_url
                            checkpoint.save()
                            break

                        fingerprints.append(fingerprint)
                        state["pages_completed"] = int(state.get("pages_completed") or 0) + 1
                        pages_this_section += 1
                        pages_completed_this_run += 1
                        if following is None:
                            state["complete"] = True
                            state["cursor_url"] = ""
                            cursor = ""
                        else:
                            state["cursor_url"] = following
                            cursor = following
                        checkpoint.save()
                        print(
                            f"  {section.name}: xong trang {display_page}, "
                            f"{len(articles_to_process)} bài; checkpoint đã lưu.",
                            flush=True,
                        )

        if errors:
            error_log = (
                args.error_log.resolve()
                if args.error_log
                else output_root / "_crawl_errors.txt"
            )
            write_text_atomic(error_log, "\n".join(errors) + "\n")
            print(f"Chi tiết lỗi: {error_log}")
        elif args.error_log:
            args.error_log.resolve().unlink(missing_ok=True)

        summary = (
            f"Kết thúc lượt chạy: quét {pages_completed_this_run} trang, "
            f"gặp {discovered_articles} bài, lưu {saved_files}, "
            f"bỏ qua {skipped_files}, lỗi {failed_articles}. "
            f"Checkpoint: {checkpoint.path}"
        )
        publish_status(summary, force=True)
        print(summary)
        return 1 if errors else 0
    finally:
        session.close()


def cleanup_python_cache() -> None:
    if os.environ.get("BAOTINTUC_SKIP_CACHE_CLEANUP") == "1":
        return
    for cache_dir in (
        SCRIPT_DIR / "__pycache__",
        SCRIPT_DIR / "baotintuc_workers" / "__pycache__",
    ):
        if not cache_dir.is_dir():
            continue
        for item in cache_dir.glob("*baotintuc*.pyc"):
            try:
                item.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    configure_console_encoding()
    try:
        args = parse_args(argv)
        try:
            return crawl(args)
        except KeyboardInterrupt:
            print(
                "\nĐã dừng. Checkpoint đã lưu; lần chạy sau sẽ tiếp tục.",
                file=sys.stderr,
            )
            return 130
        except (CrawlError, OSError, requests.RequestException) as exc:
            print(f"Lỗi: {normalize_text(str(exc))}", file=sys.stderr)
            return 1
    finally:
        cleanup_python_cache()


if __name__ == "__main__":
    raise SystemExit(main())
