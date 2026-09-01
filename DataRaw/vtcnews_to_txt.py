"""Thu thập bài từ Báo điện tử VTC News theo mục lớn/mục con và lưu TXT."""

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

HOME_URL = "https://vtcnews.vn/"
BASE_URL = HOME_URL
MENU_API_URL = "https://sv.vtcnews.vn/Misc/GetDataMenuZone"
VIDEO_PAGE_URL = "https://vtcnews.vn/Video/VideoSuggestionAjax"
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo VTC News"
MAX_HTML_SIZE = 24 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
STATUS_UPDATE_INTERVAL = 0.25

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

NEWS_HOSTS = {"vtcnews.vn", "www.vtcnews.vn"}
MENU_HOSTS = {"sv.vtcnews.vn"}
ALLOWED_HOSTS = NEWS_HOSTS | MENU_HOSTS
ARTICLE_ID_RE = re.compile(r"-ar(?P<article>\d+)\.html$", re.IGNORECASE)
CATEGORY_ID_RE = re.compile(r"-(?P<category>\d+)\.html$", re.IGNORECASE)
PAGE_PATH_RE = re.compile(r"/trang-(?P<page>\d+)\.html$", re.IGNORECASE)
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
    ".video-element",
    ".cap-video",
    ".image-element",
    ".expImage",
)
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "form",
    "button",
    "input",
    "svg",
    ".related-news",
    ".detail-related",
    ".detail-link-related",
    ".author-make",
    ".detail-author",
    ".colum-char",
    ".source-div",
    ".source-div-link",
    "#source_line",
    "[class*='advert']",
    "[class*='social']",
    "[class*='share']",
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
    r"^\(?\s*(?:ảnh|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh)\s*[:\-–—]",
    re.IGNORECASE,
)
INLINE_PHOTO_CREDIT_RE = re.compile(r"\s[-–—]\s*Ảnh\s*:\s*", re.IGNORECASE)
BYLINE_OR_SOURCE_RE = re.compile(
    r"^\(?\s*(?:tác giả|nguồn)\s*[:\-–—]", re.IGNORECASE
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
        raise CrawlError(f"URL ra ngoài hệ thống VTC News: {url}")
    scheme = "https"
    return urlunsplit((scheme, host, parsed.path or "/", parsed.query, ""))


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
                probe = content[:400_000].lower()
                if any(
                    marker in probe
                    for marker in (
                        b"cf-chl-",
                        b"enable javascript and cookies to continue",
                        b"<title>just a moment...</title>",
                        b"checking your browser before accessing",
                    )
                ):
                    raise CrawlError(f"VTC News trả về trang chặn tự động: {normalized_url}")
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


def fetch_menu_json(session: requests.Session, limiter: RateLimiter) -> object:
    """Tải API menu chính thức và chỉ chấp nhận JSON trong giới hạn."""
    normalized_url = normalize_official_url(MENU_API_URL)
    last_error = ""
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            with session.get(
                normalized_url,
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "Referer": HOME_URL,
                },
                timeout=(10, 45),
                allow_redirects=True,
                stream=True,
            ) as response:
                status = response.status_code
                final_url = normalize_official_url(response.url or normalized_url)
                final_host = (urlsplit(final_url).hostname or "").lower()
                if final_host not in MENU_HOSTS:
                    raise CrawlError(f"API menu chuyển ra ngoài VTC News: {final_url}")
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
                    raise CrawlError(f"HTTP {status} khi tải API menu VTC News")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_HTML_SIZE:
                        raise CrawlError("JSON menu VTC News vượt quá giới hạn dung lượng.")
                    chunks.append(chunk)
                try:
                    return json.loads(b"".join(chunks).decode("utf-8-sig"))
                except (UnicodeError, json.JSONDecodeError) as exc:
                    raise CrawlError("API menu VTC News không trả về JSON hợp lệ.") from exc
        except (CrawlError, OSError, requests.RequestException) as exc:
            last_error = normalize_text(str(exc))
            if isinstance(exc, CrawlError) and last_error.startswith("HTTP "):
                raise
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise CrawlError(
                    f"Không tải được menu VTC News: {last_error}"
                ) from exc
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
    raise CrawlError(f"Không tải được menu VTC News: {last_error}")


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
    clean_url = urlunsplit(("https", "vtcnews.vn", parsed.path, "", ""))
    return clean_url, article_id


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-{article_id}"
    raw_stem = re.sub(
        rf"-ar{re.escape(article_id)}$", "", raw_stem, flags=re.IGNORECASE
    )
    stem = safe_name(raw_stem, "bai-bao", max_length=180 - len(suffix)).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_menu_record(record: object) -> Section | None:
    if not isinstance(record, dict):
        return None
    name = normalize_text(str(record.get("Name") or ""))
    href = normalize_text(str(record.get("Link") or ""))
    if not name or not href:
        return None
    try:
        url = normalize_official_url(href, HOME_URL)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    if (parsed.hostname or "").lower() not in NEWS_HOSTS:
        return None
    if not parsed.path.lower().endswith(".html"):
        return None
    if article_id_from_url(url) is not None or PAGE_PATH_RE.search(parsed.path):
        return None
    canonical = urlunsplit(("https", "vtcnews.vn", parsed.path, parsed.query, ""))
    return Section(name=name, url=canonical)


def _find_menu_zone(payload: object, zone_code: str) -> dict[str, object] | None:
    if isinstance(payload, dict):
        if str(payload.get("ZoneCode") or "").casefold() == zone_code.casefold():
            return payload
        for value in payload.values():
            if isinstance(value, (dict, list)):
                found = _find_menu_zone(value, zone_code)
                if found is not None:
                    return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_menu_zone(value, zone_code)
            if found is not None:
                return found
    return None


def _parse_navigation(payload: object) -> list[MajorSection]:
    top_zone = _find_menu_zone(payload, "menu_tab_pc")
    expanded_zone = _find_menu_zone(payload, "menu_ex_pc")
    if top_zone is None or expanded_zone is None:
        return []

    top_records = top_zone.get("ListParent")
    expanded_records = expanded_zone.get("ListParent")
    if not isinstance(top_records, list) or not isinstance(expanded_records, list):
        return []

    expanded_by_category: dict[str, dict[str, object]] = {}
    expanded_by_url: dict[str, dict[str, object]] = {}
    for record in expanded_records:
        if not isinstance(record, dict):
            continue
        category_id = record.get("CateId")
        if category_id is not None:
            expanded_by_category[str(category_id)] = record
        section = _section_from_menu_record(record)
        if section is not None:
            expanded_by_url[section.url] = record

    majors: list[MajorSection] = []
    seen_major_urls: set[str] = set()
    for record in top_records:
        if not isinstance(record, dict):
            continue
        major = _section_from_menu_record(record)
        if major is None or major.url in seen_major_urls:
            continue
        category_id = record.get("CateId")
        expanded = (
            expanded_by_category.get(str(category_id))
            if category_id is not None
            else None
        ) or expanded_by_url.get(major.url)
        children = expanded.get("ListChild") if expanded is not None else None
        subcategories: list[Section] = []
        seen_sub_urls: set[str] = {major.url}
        if isinstance(children, list):
            for child_record in children:
                child = _section_from_menu_record(child_record)
                if child is None or child.url in seen_sub_urls:
                    continue
                seen_sub_urls.add(child.url)
                subcategories.append(child)
        majors.append(MajorSection(major.name, major.url, tuple(subcategories)))
        seen_major_urls.add(major.url)
    return majors


def discover_navigation(
    session: requests.Session, limiter: RateLimiter
) -> list[MajorSection]:
    """Xác nhận trang chủ rồi đọc menu desktop từ API chính thức VTC News."""
    fetch_html(session, HOME_URL, limiter)
    majors = _parse_navigation(fetch_menu_json(session, limiter))
    if len(majors) < 10:
        raise CrawlError(
            "Menu VTC News không còn đúng cấu trúc dự kiến "
            f"(chỉ đọc được {len(majors)} mục lớn)."
        )
    return majors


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
    html: bytes,
    base_url: str,
    *,
    initial_page: bool,
    video_fragment: bool = False,
) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    if video_fragment:
        anchors = soup.select("a[href]")
    else:
        selector = (
            ".grid-top-news a[href], .layout-46 a[href], "
            ".cate-suggest-isolate a[href]"
            if initial_page
            else ".cate-suggest-isolate a[href]"
        )
        anchors = soup.select(selector)
        if (
            not anchors
            and soup.select_one(".list-articles[data-page], .btn-sugges") is not None
        ):
            anchors = soup.select(
                ".list-articles a[href], .top-video a[href], "
                ".nd-detail-video header a[href]"
            )
    if not anchors:
        # Chỉ fallback trong thẻ bài/listing; không quét menu, footer hay sidebar.
        anchors = soup.select(
            "article a[href], .list-articles a[href], .news-list a[href], "
            ".category-list a[href]"
        )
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


def _standard_next_url(soup: BeautifulSoup, current_url: str) -> str | None:
    current_path = urlsplit(current_url).path
    current_match = PAGE_PATH_RE.search(current_path)
    current_page = int(current_match.group("page")) if current_match is not None else 1
    if current_match is not None:
        category_root = current_path[: current_match.start()].rstrip("/")
    else:
        category_root = re.sub(r"\.html$", "", current_path, flags=re.IGNORECASE)

    candidates: list[tuple[int, str]] = []
    for anchor in soup.select(
        "div.view-more.tc > a[href], a[rel~='next'][href], "
        ".pagination a[href], .pager a[href], [class*='paging'] a[href], a[href]"
    ):
        try:
            candidate = normalize_official_url(str(anchor.get("href", "")), current_url)
        except CrawlError:
            continue
        parsed = urlsplit(candidate)
        if (parsed.hostname or "").lower() not in NEWS_HOSTS:
            continue
        page_match = PAGE_PATH_RE.search(parsed.path)
        if page_match is None:
            continue
        candidate_root = parsed.path[: page_match.start()].rstrip("/")
        page_number = int(page_match.group("page"))
        if candidate_root != category_root or page_number <= current_page:
            continue
        normalized = urlunsplit(
            ("https", "vtcnews.vn", parsed.path, parsed.query, "")
        )
        candidates.append((page_number, normalized))
    return min(candidates, default=(0, ""))[1] or None


def _category_id(section_url: str, soup: BeautifulSoup) -> str | None:
    match = CATEGORY_ID_RE.search(urlsplit(section_url).path)
    if match is not None:
        return match.group("category")
    node = soup.select_one(".tt_category_id[content], meta.tt_category_id[content]")
    raw = normalize_text(str(node.get("content", ""))) if node is not None else ""
    return raw if raw.isdigit() else None


def _video_first_api_index(soup: BeautifulSoup) -> int:
    node = soup.select_one(".list-articles[data-page]")
    raw = normalize_text(str(node.get("data-page", ""))) if node is not None else ""
    if raw.isdigit():
        return int(raw) + 1
    return 1


def fetch_video_listing_page(
    session: requests.Session,
    category_id: str,
    page_index: int,
    referer: str,
    limiter: RateLimiter,
) -> bytes:
    """Lấy một trang gợi ý video; endpoint này chỉ chấp nhận POST form."""
    normalized_url = normalize_official_url(VIDEO_PAGE_URL)
    last_error = ""
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            with session.post(
                normalized_url,
                data={"pageIndex": str(page_index), "categoryId": category_id},
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": referer,
                    "Accept": "text/html, */*;q=0.8",
                },
                timeout=(10, 45),
                allow_redirects=True,
                stream=True,
            ) as response:
                status = response.status_code
                final_url = normalize_official_url(response.url or normalized_url)
                if (urlsplit(final_url).hostname or "").lower() not in NEWS_HOSTS:
                    raise CrawlError(f"API video chuyển ra ngoài VTC News: {final_url}")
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
                    raise CrawlError(
                        f"HTTP {status} khi tải trang video {page_index}"
                    )
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_HTML_SIZE:
                        raise CrawlError("Trang video VTC News vượt giới hạn dung lượng.")
                    chunks.append(chunk)
                content = b"".join(chunks)
                probe = content[:400_000].lower()
                if b"cf-chl-" in probe or b"<title>just a moment...</title>" in probe:
                    raise CrawlError("VTC News trả về trang chặn tự động cho API video.")
                return content
        except (CrawlError, OSError, requests.RequestException) as exc:
            last_error = normalize_text(str(exc))
            if isinstance(exc, CrawlError) and last_error.startswith("HTTP "):
                raise
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise CrawlError(
                    f"Không tải được trang video {page_index}: {last_error}"
                ) from exc
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
    raise CrawlError(f"Không tải được trang video {page_index}: {last_error}")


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
    """Quét phân trang HTML thường hoặc API POST của khu vực video."""
    collected: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    errors: list[str] = []
    previous_fingerprint: tuple[str, ...] | None = None

    try:
        initial_html, final_url = fetch_html(session, section.url, limiter)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return [], [f"{section.url}\t{normalize_text(str(exc))}"]

    initial_soup = BeautifulSoup(initial_html, "html.parser")

    def accept_page(
        html: bytes,
        base_url: str,
        page_number: int,
        *,
        initial: bool,
        video_fragment: bool = False,
    ) -> int:
        nonlocal previous_fingerprint
        raw_articles = _article_links_from_html(
            html,
            base_url,
            initial_page=initial,
            video_fragment=video_fragment,
        )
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
    if max_pages == 1 or first_count < 0:
        return collected, errors

    next_url = _standard_next_url(initial_soup, final_url)
    if next_url is not None:
        visited_urls = {urlunsplit(urlsplit(final_url)._replace(fragment=""))}
        page_number = 2
        while next_url is not None:
            if max_pages and page_number > max_pages:
                break
            if max_articles and len(collected) >= max_articles:
                break
            if next_url in visited_urls:
                break
            visited_urls.add(next_url)
            try:
                page_html, page_final_url = fetch_html(session, next_url, limiter)
            except (CrawlError, OSError, requests.RequestException) as exc:
                errors.append(f"{next_url}\t{normalize_text(str(exc))}")
                break
            normalized_final = urlunsplit(urlsplit(page_final_url)._replace(fragment=""))
            if normalized_final in visited_urls and normalized_final != next_url:
                break
            if not page_html.strip():
                if on_progress is not None:
                    on_progress(
                        f"{section.name}: trang {page_number} rỗng | "
                        f"tìm {len(collected)} bài"
                    )
                break
            new_count = accept_page(
                page_html, page_final_url, page_number, initial=False
            )
            if new_count <= 0:
                break
            next_url = _standard_next_url(
                BeautifulSoup(page_html, "html.parser"), page_final_url
            )
            page_number += 1
        return collected, errors

    is_video_listing = initial_soup.select_one(
        ".list-articles[data-page], .btn-sugges"
    ) is not None
    category_id = _category_id(final_url, initial_soup)
    if not is_video_listing or category_id is None:
        return collected, errors

    api_index = _video_first_api_index(initial_soup)
    page_number = 2
    while True:
        if max_pages and page_number > max_pages:
            break
        if max_articles and len(collected) >= max_articles:
            break
        try:
            page_html = fetch_video_listing_page(
                session, category_id, api_index, final_url, limiter
            )
        except (CrawlError, OSError, requests.RequestException) as exc:
            errors.append(
                f"{VIDEO_PAGE_URL}?categoryId={category_id}&pageIndex={api_index}"
                f"\t{normalize_text(str(exc))}"
            )
            break
        if not page_html.strip():
            if on_progress is not None:
                on_progress(
                    f"{section.name}: trang {page_number} rỗng | tìm {len(collected)} bài"
                )
            break
        new_count = accept_page(
            page_html,
            final_url,
            page_number,
            initial=False,
            video_fragment=True,
        )
        if new_count <= 0:
            break
        api_index += 1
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
    def find_article(
        value: object, accepted_types: set[str]
    ) -> dict[str, object] | None:
        if isinstance(value, dict):
            kind = value.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(item).casefold() in accepted_types for item in kinds):
                return value
            if "@graph" in value:
                found = find_article(value["@graph"], accepted_types)
                if found is not None:
                    return found
            for child in value.values():
                if isinstance(child, (dict, list)):
                    found = find_article(child, accepted_types)
                    if found is not None:
                        return found
        elif isinstance(value, list):
            for child in value:
                found = find_article(child, accepted_types)
                if found is not None:
                    return found
        return None

    payloads: list[object] = []
    for script in soup.select("script[type='application/ld+json']"):
        raw = script.string or script.get_text()
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        payloads.append(payload)
    for accepted_types in ({"newsarticle", "article"}, {"videoobject"}):
        for payload in payloads:
            found = find_article(payload, accepted_types)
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
    if (
        not value
        or CAPTION_OR_CREDIT_RE.match(value)
        or BYLINE_OR_SOURCE_RE.match(value)
        or INLINE_PHOTO_CREDIT_RE.search(value)
    ):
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
            or BYLINE_OR_SOURCE_RE.match(value)
            or INLINE_PHOTO_CREDIT_RE.search(value)
        ):
            continue
        if not result or result[-1].casefold() != value.casefold():
            result.append(value)
    return result


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    page_title = _node_text(soup.select_one("title"))
    normal_root = soup.select_one("article.nd-detail")
    video_root = soup.select_one(".nd-detail-video")
    if (
        normal_root is None
        and video_root is None
        or fold_for_match(page_title).startswith("trang khong ton tai")
    ):
        raise CrawlError("Trang không phải bài viết hợp lệ của VTC News.")

    payload = _news_json_ld(soup)
    author_markers = _author_names(payload)
    for node in soup.select(
        ".detail-author, .colum-char, .author-make, [data-role='author']"
    ):
        value = _node_text(node)
        if value:
            author_markers.add(value.casefold())

    if normal_root is not None:
        title_node = normal_root.select_one("header h1") or normal_root.select_one("h1")
        sapo_node = normal_root.select_one(
            ".content-wrapper > h2.font18.bold.inline-nb"
        )
    else:
        assert video_root is not None
        title_node = video_root.select_one("header h1.size-title") or video_root.select_one(
            "header h1, h1"
        )
        sapo_node = video_root.select_one(":scope > p.gray-51.font16.mb10")

    title = _node_text(title_node) or _metadata_text(payload, "headline")
    sapo = _node_text(sapo_node)
    if not sapo:
        sapo = _metadata_text(payload, "description") or _first_meta_content(
            soup,
            ("meta[property='og:description']", "meta[name='description']"),
        )

    body = None
    if normal_root is not None:
        body = normal_root.select_one(".edittor-content") or normal_root.select_one(
            "[itemprop='articleBody']"
        )
        if body is None:
            body = soup.select_one(".edittor-content, [itemprop='articleBody']")
        if body is None:
            raise CrawlError("Trang không có vùng nội dung bài VTC News.")
    elif video_root is not None:
        body = video_root.select_one(
            ".edittor-content, [itemprop='articleBody'], .video-transcript"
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
            raise CrawlError(f"Bài chuyển sang URL không đúng mã ban đầu: {final_url}")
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
            "Tự đọc mục lớn/mục con của Báo điện tử VTC News và tải bài thành "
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
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo VTC News)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục; 0 = quét tới khi hết trang",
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
        default=4,
        help="Số bài tải đồng thời trong worker, từ 1 đến 32",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Khoảng cách tối thiểu giữa các request, tính bằng giây",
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
                "Đang đọc trang chủ và menu chính thức của VTC News...",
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
    """Chỉ xóa bytecode thuộc crawler VTC News, không chạm crawler báo khác."""
    if os.environ.get("VTCNEWS_SKIP_CACHE_CLEANUP") == "1":
        return
    base_dir = Path(__file__).resolve().parent
    cache_dir = base_dir / "__pycache__"
    if cache_dir.is_dir():
        try:
            for pattern in ("vtcnews_to_txt.*.pyc", "vtcnews_parallel.*.pyc"):
                for item in cache_dir.glob(pattern):
                    item.unlink(missing_ok=True)
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa hết cache VTC News: {normalize_text(str(exc))}",
                file=sys.stderr,
            )
    workers_cache = base_dir / "vtcnews_workers" / "__pycache__"
    if workers_cache.is_dir():
        try:
            for item in workers_cache.glob("*.pyc"):
                item.unlink(missing_ok=True)
            if not any(workers_cache.iterdir()):
                workers_cache.rmdir()
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa cache worker VTC News: {normalize_text(str(exc))}",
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
