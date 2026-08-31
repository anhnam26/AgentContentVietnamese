"""Thu thập bài 24H theo mục lớn/mục con và lưu thành tệp TXT sạch."""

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
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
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

BASE_URL = "https://www.24h.com.vn/"
SUBMENU_URL = "https://icdn.24h.com.vn/upload/html_submenu/sub_menu_{category_id}.html"
AJAX_HOST = "24h.24hstatic.com"
FULL_MENU_URL = "https://24h.24hstatic.com/ajax/box_menu_trai_trang_chu/index/3/1/0"
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo 24H"
MAX_HTML_SIZE = 20 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
STATUS_UPDATE_INTERVAL = 0.25

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

ARTICLE_ID_RE = re.compile(r"-c(?P<category>\d+)a(?P<article>\d+)\.html$", re.IGNORECASE)
CATEGORY_PATH_RE = re.compile(r"-c(?P<category>\d+)(?:e\d+)?\.html$", re.IGNORECASE)
AJAX_TEMPLATE_RE = re.compile(r"https?://[^'\"\s]+\{page\}[^'\"\s]*", re.IGNORECASE)
AJAX_PATH_RE = re.compile(r"(?:https?://[^'\"\s]+)?/ajax/[^'\"\s]+", re.IGNORECASE)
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
    "track",
    "iframe",
    "svg",
    "canvas",
    "amp-img",
    "amp-video",
    ".news-image",
    ".img_chu_thich_0407",
    ".v-24h-media-player",
    "[id^='zplayer_']",
    "[class*='caption']",
    "[class*='image-caption']",
)
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "form",
    "button",
    "nav",
    ".bv-lq",
    ".content-bv-lq",
    ".atclRdSbIn",
    ".box_tin_lien_quan_duoi_noi_dung_bai_pc",
    "[class*='tin_lien_quan']",
    "[class*='related']",
    "#zone_banner_sponser_product",
    "[id^='ADS_']",
    "[id*='ADS_']",
    "[class*='banner']",
    "[class*='advert']",
    "[class*='social']",
    "[class*='share']",
    ".nguontin",
    ".source-time-art24h",
    ".shortvid-auth-24h",
    ".shortvid-source-24h",
    "[class*='nguontin']",
    ".tuht_all",
    ".audioNews",
)
TEXT_NODE_SELECTOR = "h2, h3, h4, h5, p, li, blockquote, q, th, td, div.NLPlaceholderShow"

CAPTION_OR_CREDIT_RE = re.compile(
    r"^(?:\(\s*(?:ảnh|photo|video|clip)\b.*\)|"
    r"(?:ảnh(?!\s+hưởng)|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh)\s*:.*)$",
    re.IGNORECASE,
)

ABBREVIATIONS = (
    "PGS.TS.", "GS.TS.", "TS.BS.", "BS.CKI.", "BS.CKII.",
    "TP. HCM", "TP.HCM", "T.Ư.", "Th.S.", "ThS.", "ĐH.", "ĐHQG.",
    "PGS.", "GS.", "TS.", "BS.", "KS.", "KTS.", "TP.", "Q.", "P.",
    "H.", "v.v.", "v.d.", "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.",
    "Inc.", "Ltd.",
)
PROTECTED_DOT = "\ue000"
ABBREVIATION_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(ABBREVIATIONS, key=len, reverse=True))) + r")(?!\w)",
    re.IGNORECASE,
)
DOTTED_INITIALS_RE = re.compile(r"(?<!\w)(?:[^\W\d_]\.){2,}", re.UNICODE)
DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|vn|org|net|edu|gov|io|co)\b", re.IGNORECASE)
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
    """Giãn thời điểm bắt đầu request giữa mọi luồng và mọi worker."""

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
                wait_seconds = max(0.0, self._next_request - time.monotonic())
                self._next_request = max(time.monotonic(), self._next_request) + self.delay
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
            "Referer": BASE_URL,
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


def is_official_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host == "24h.com.vn" or host.endswith(".24h.com.vn")


def normalize_24h_url(
    raw_url: str,
    base_url: str = BASE_URL,
    *,
    allow_ajax_host: bool = False,
) -> str:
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
    allowed_host = is_official_host(host) or (allow_ajax_host and host == AJAX_HOST)
    if port not in {None, 80, 443} or not allowed_host:
        raise CrawlError(f"URL chuyển ra ngoài hệ thống 24H: {url}")
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, ""))


def fetch_html(
    session: requests.Session, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    normalized_url = normalize_24h_url(url, allow_ajax_host=True)
    last_error = ""
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            current_url = normalized_url
            response: requests.Response | None = None
            for _ in range(6):
                response = session.get(current_url, timeout=(10, 45), allow_redirects=False)
                if response.status_code not in {301, 302, 303, 307, 308}:
                    break
                location = response.headers.get("Location", "").strip()
                response.close()
                if not location:
                    raise CrawlError(f"Chuyển hướng thiếu Location: {current_url}")
                # Xác thực đích trước request kế tiếp, không gửi request ra host ngoài phạm vi.
                current_url = normalize_24h_url(location, current_url, allow_ajax_host=True)
            else:
                raise CrawlError(f"Quá nhiều lần chuyển hướng: {normalized_url}")
            assert response is not None
            final_url = normalize_24h_url(response.url or current_url, allow_ajax_host=True)
            status = response.status_code
            if status in RETRY_STATUS_CODES and attempt + 1 < MAX_FETCH_ATTEMPTS:
                wait_seconds = float(min(2**attempt, 8))
                if status == 429:
                    limiter.penalize(max(1.0, wait_seconds))
                else:
                    time.sleep(wait_seconds + random.uniform(0.0, 0.25))
                continue
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if content_type and not any(item in content_type.lower() for item in ("html", "text/plain")):
                raise CrawlError(f"Phản hồi không phải HTML ({content_type}): {normalized_url}")
            body = response.content
            if len(body) > MAX_HTML_SIZE:
                raise CrawlError(
                    f"Trang HTML lớn hơn {MAX_HTML_SIZE // 1024 // 1024} MB: {normalized_url}"
                )
            return body, final_url
        except (requests.RequestException, CrawlError, OSError) as exc:
            last_error = normalize_text(str(exc))
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise CrawlError(f"Không tải được {normalized_url}: {last_error}") from exc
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
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def matches_filters(name: str, filters: list[str] | None) -> bool:
    if not filters:
        return True
    folded_name = fold_for_match(name)
    return any(fold_for_match(item) in folded_name for item in filters)


def article_parts_from_url(url: str) -> tuple[str, str] | None:
    match = ARTICLE_ID_RE.search(urlsplit(url).path)
    if match is None:
        return None
    return match.group("category"), match.group("article")


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_24h_url(raw_url, base_url)
    except CrawlError:
        return None
    parts = article_parts_from_url(url)
    if parts is None:
        return None
    category_id, article_id = parts
    parsed = urlsplit(url)
    clean_url = urlunsplit(("https", "www.24h.com.vn", parsed.path, "", ""))
    return clean_url, f"c{category_id}a{article_id}"


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-{article_id}"
    raw_stem = re.sub(re.escape(suffix) + r"$", "", raw_stem, flags=re.IGNORECASE)
    stem = safe_name(raw_stem, "bai-bao", max_length=180 - len(suffix)).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = str(anchor.get("href", "")).strip()
    if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    try:
        url = normalize_24h_url(href, base_url)
    except CrawlError:
        return None
    if CATEGORY_PATH_RE.search(urlsplit(url).path) is None:
        return None
    name = normalize_text(anchor.get_text(" ", strip=True))
    if not name:
        return None
    return Section(name=name, url=url)


def _major_menu_entries(homepage_html: bytes) -> list[tuple[Section, str]]:
    soup = BeautifulSoup(homepage_html, "html.parser")
    nav = soup.select_one("nav#menu-24h-main-2023")
    if nav is None:
        raise CrawlError("Không tìm thấy thanh chuyên mục chính của 24H.")
    menu = nav.find("ul")
    if menu is None:
        raise CrawlError("Thanh chuyên mục 24H không có danh sách mục lớn.")
    result: list[tuple[Section, str]] = []
    seen: set[str] = set()
    for item in menu.find_all("li", recursive=False):
        anchor = item.find("a", href=True, recursive=False) or item.find("a", href=True)
        if anchor is None:
            continue
        section = _section_from_anchor(anchor, BASE_URL)
        if section is None or section.url in seen or "/mxh/" in urlsplit(section.url).path.casefold():
            continue
        match = CATEGORY_PATH_RE.search(urlsplit(section.url).path)
        if match is None:
            continue
        category_id = match.group("category")
        onmouseover = str(item.get("onmouseover", ""))
        event_match = re.search(r"showHideMenuHorizontalHeader\(\s*1\s*,\s*(\d+)", onmouseover)
        if event_match is not None:
            category_id = event_match.group(1)
        result.append((section, category_id))
        seen.add(section.url)
    if not result:
        raise CrawlError("Không đọc được mục lớn nào từ thanh điều hướng 24H.")
    return result


def _parse_submenu(html: bytes, major_url: str) -> tuple[Section, ...]:
    soup = BeautifulSoup(html, "html.parser")
    result: list[Section] = []
    seen: set[str] = set()
    for anchor in soup.select("a[href]"):
        section = _section_from_anchor(anchor, major_url)
        if section is None or section.url in seen:
            continue
        # Mẫu -c<id>a<id>.html là bài báo, không phải mục con.
        if article_parts_from_url(section.url) is not None:
            continue
        result.append(section)
        seen.add(section.url)
    return tuple(result)


def _parse_full_navigation(html: bytes) -> list[MajorSection]:
    """Đọc menu hamburger đầy đủ; menu ngang chỉ hiển thị một phần chuyên mục."""
    soup = BeautifulSoup(html, "html.parser")
    majors: list[MajorSection] = []
    seen_majors: set[str] = set()
    excluded_names = {"24h rss"}
    for box in soup.select(".slide-menu24h-t .box-items-inner"):
        major_anchor = box.select_one("header.text-cm a[href]")
        if major_anchor is None:
            continue
        major = _section_from_anchor(major_anchor, BASE_URL)
        if major is None or major.url in seen_majors:
            continue
        if fold_for_match(major.name) in excluded_names:
            continue
        children: list[Section] = []
        seen_children: set[str] = set()
        for anchor in box.select("ul.sub-menu > li > a[href]"):
            child = _section_from_anchor(anchor, major.url)
            if child is None or child.url in seen_children:
                continue
            if article_parts_from_url(child.url) is not None:
                continue
            children.append(child)
            seen_children.add(child.url)
        majors.append(MajorSection(major.name, major.url, tuple(children)))
        seen_majors.add(major.url)
    return majors


def discover_navigation(homepage_html: bytes, limiter: RateLimiter) -> list[MajorSection]:
    """Đọc mục lớn trên thanh đầu trang và mục con từ menu động chính thức của 24H."""
    try:
        full_html, _ = fetch_html(build_session(), FULL_MENU_URL, limiter)
        full_majors = _parse_full_navigation(full_html)
        if len(full_majors) >= 15:
            return full_majors
        print(
            f"Cảnh báo: menu đầy đủ 24H chỉ đọc được {len(full_majors)} mục; dùng menu ngang dự phòng.",
            file=sys.stderr,
        )
    except (CrawlError, OSError, requests.RequestException) as exc:
        print(f"Cảnh báo: chưa đọc được menu đầy đủ 24H: {normalize_text(str(exc))}", file=sys.stderr)

    entries = _major_menu_entries(homepage_html)

    def load_submenu(entry: tuple[Section, str]) -> tuple[Section, tuple[Section, ...], str]:
        major, category_id = entry
        try:
            html, _ = fetch_html(build_session(), SUBMENU_URL.format(category_id=category_id), limiter)
            return major, _parse_submenu(html, major.url), ""
        except (CrawlError, OSError, requests.RequestException) as exc:
            return major, (), normalize_text(str(exc))

    loaded: dict[str, tuple[tuple[Section, ...], str]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(entries))) as executor:
        futures = {executor.submit(load_submenu, entry): entry[0].url for entry in entries}
        for future in as_completed(futures):
            major, subcategories, error = future.result()
            loaded[major.url] = (subcategories, error)

    majors: list[MajorSection] = []
    for major, _ in entries:
        subcategories, error = loaded.get(major.url, ((), "Không nhận được phản hồi menu"))
        if error:
            print(f"Cảnh báo: chưa đọc được mục con của {major.name}: {error}", file=sys.stderr)
        majors.append(MajorSection(major.name, major.url, subcategories))
    return majors


def sections_for_major(major: MajorSection, filters: list[str] | None = None) -> list[Section]:
    # 24H không có mục con “Tất cả” chung; không tự tạo mục giả.
    sections = list(major.subcategories) or [Section(major.name, major.url)]
    return [section for section in sections if matches_filters(section.name, filters)]


def print_navigation(majors: list[MajorSection], filters: list[str] | None = None) -> None:
    for major in majors:
        print(f"{major.name}\t{major.url}")
        for section in sections_for_major(major, filters):
            print(f"  - {section.name}\t{section.url}")


def _article_links_from_html(html: bytes, base_url: str, *, initial_page: bool) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    roots: list[Tag | BeautifulSoup] = []
    if initial_page:
        latest = soup.select_one("section#tin_bai_noi_bat_khac")
        if latest is not None:
            roots.append(latest)
        if not roots:
            # Trang Magazine có nhiều khối tuyển chọn lớn; danh sách phân trang
            # thực nằm riêng trong .list-mgz-news ở cuối vùng nội dung.
            magazine_listing = soup.select_one("#left .list-mgz-news") or soup.select_one(
                "main.list-mgz .list-mgz-news"
            )
            if magazine_listing is not None:
                roots.append(magazine_listing)
        if not roots:
            special_listing = soup.select_one("#left #id_box_video_highlight_lan_2")
            if special_listing is not None:
                roots.append(special_listing)
        if not roots:
            placeholder = soup.select_one("#left [id^='div_box_template_tin_noi_bat']")
            if placeholder is not None:
                ancestor = placeholder.find_parent(id=re.compile(r"^id_box_video_highlight_lan_"))
                if ancestor is None:
                    ancestor = placeholder.find_parent("section")
                roots.append(ancestor or placeholder.parent or placeholder)
        if not roots:
            roots.extend(soup.select("section.cate-24h-foot-home-latest"))
        if not roots:
            main = soup.select_one("main")
            roots.append(main if main is not None else soup)
    else:
        roots.append(soup)

    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for root in roots:
        if initial_page and root.select_one(".cate-24h-foot-home-latest-list__box") is not None:
            anchors = root.select(".cate-24h-foot-home-latest-list__box a[href]")
        else:
            anchors = root.select("article a[href]")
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


def _ajax_url_from_onclick(onclick: str) -> str | None:
    onclick = onclick.replace("\\/", "/").replace("&amp;", "&")
    template_match = AJAX_TEMPLATE_RE.search(onclick)
    if template_match is not None:
        candidate = template_match.group(0)
    else:
        path_match = AJAX_PATH_RE.search(onclick)
        if path_match is None:
            return None
        candidate = path_match.group(0)
        if candidate.startswith("/ajax/"):
            candidate = f"https://{AJAX_HOST}{candidate}"
    try:
        normalized = normalize_24h_url(candidate, allow_ajax_host=True)
    except CrawlError:
        return None
    return normalized if urlsplit(normalized).hostname == AJAX_HOST else None


def _listing_metadata(html: bytes) -> tuple[int | None, str | None, str | None]:
    soup = BeautifulSoup(html, "html.parser")
    max_page: int | None = None
    for node in soup.select("#tin_bai_noi_bat_khac[data-max-page], [id^='div_box_template_tin_bai_noi_bat_khac'][data-max-page]"):
        raw = str(node.get("data-max-page", "")).strip()
        if raw.isdigit():
            value = int(raw)
            max_page = max(value, max_page or 0)

    ajax_template: str | None = None
    chained_next: str | None = None
    prioritized_nodes = list(
        soup.select(
            ".list-mgz-news [onclick*='AjaxAction'], "
            ".list-mgz-news a[href*='AjaxAction']"
        )
    )
    prioritized_nodes.extend(
        node
        for node in soup.select(
            "[onclick*='ajax_xem_them'], [onclick*='AjaxAction'], a[href*='AjaxAction']"
        )
        if node not in prioritized_nodes
    )
    for node in prioritized_nodes:
        action = str(node.get("onclick", "")) or str(node.get("href", ""))
        candidate = _ajax_url_from_onclick(action)
        if candidate is None:
            continue
        if "{page}" in candidate:
            ajax_template = candidate
            break
        if chained_next is None and any(
            endpoint in candidate
            for endpoint in (
                "/ajax/box_template_tin_noi_bat/",
                "/ajax/box_bai_viet_listing_magazine/",
            )
        ):
            chained_next = candidate
    return max_page, ajax_template, chained_next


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
    """Quét trang đầu và các phản hồi “Xem thêm” AJAX được chính trang khai báo."""
    collected: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    errors: list[str] = []

    try:
        initial_html, final_url = fetch_html(session, section.url, limiter)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return [], [f"{section.url}\t{normalize_text(str(exc))}"]

    advertised_max_page, ajax_template, chained_next = _listing_metadata(initial_html)
    vpage_mode = ajax_template is None and chained_next is None
    previous_fingerprint: tuple[str, ...] | None = None

    def accept_page(html: bytes, base_url: str, page_number: int, *, initial: bool) -> int:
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
            limit_text = str(advertised_max_page) if advertised_max_page is not None else "?"
            on_progress(
                f"{section.name}: trang {page_number}/{limit_text} | tìm {len(collected)} bài"
            )
        return len(page_new)

    first_count = accept_page(initial_html, final_url, 1, initial=True)
    if max_articles and len(collected) >= max_articles:
        return collected, errors
    if max_pages == 1 or first_count < 0:
        return collected, errors

    page_number = 2
    while True:
        if max_pages and page_number > max_pages:
            break
        if max_articles and len(collected) >= max_articles:
            break
        if ajax_template is not None:
            page_url = ajax_template.replace("{page}", str(page_number))
        elif chained_next is not None:
            page_url = chained_next
        else:
            parsed_section = urlsplit(section.url)
            page_url = urlunsplit(
                (
                    parsed_section.scheme,
                    parsed_section.netloc,
                    parsed_section.path,
                    f"vpage={page_number}",
                    "",
                )
            )
        try:
            page_html, page_final_url = fetch_html(session, page_url, limiter)
        except (CrawlError, OSError, requests.RequestException) as exc:
            errors.append(f"{page_url}\t{normalize_text(str(exc))}")
            break
        # vpage trả lại toàn bộ trang chuyên mục (kèm sidebar/menu), vì vậy phải
        # áp dụng cùng vùng listing hẹp như trang đầu. Hai dạng AJAX còn lại chỉ
        # trả fragment danh sách nên được đọc trực tiếp.
        new_count = accept_page(
            page_html,
            page_final_url,
            page_number,
            initial=vpage_mode,
        )
        if new_count <= 0:
            break
        if ajax_template is None and not vpage_mode:
            _, _, chained_next = _listing_metadata(page_html)
            if chained_next is None:
                break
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
        sentence = normalize_text(protected[start : match.end()].replace(PROTECTED_DOT, "."))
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
    def find_news(value: object) -> dict[str, object] | None:
        if isinstance(value, dict):
            kind = value.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(item).casefold() in {"newsarticle", "article"} for item in kinds):
                return value
            if "@graph" in value:
                found = find_news(value["@graph"])
                if found is not None:
                    return found
            for child in value.values():
                if isinstance(child, (dict, list)):
                    found = find_news(child)
                    if found is not None:
                        return found
        elif isinstance(value, list):
            for child in value:
                found = find_news(child)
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
        found = find_news(payload)
        if found is not None:
            return found
    return None


def _metadata_text(payload: dict[str, object] | None, key: str) -> str:
    if payload is None:
        return ""
    value = payload.get(key)
    if not isinstance(value, str):
        return ""
    return normalize_text(BeautifulSoup(value, "html.parser").get_text(" ", strip=True))


def _author_names(payload: dict[str, object] | None) -> set[str]:
    if payload is None:
        return set()
    raw = payload.get("author")
    values = raw if isinstance(raw, list) else [raw]
    result: set[str] = set()
    for value in values:
        if isinstance(value, dict):
            name = value.get("name")
        else:
            name = value
        if isinstance(name, str):
            normalized = normalize_text(name)
            if normalized:
                result.add(normalized.casefold())
    return result


def _node_text(node: Tag | None) -> str:
    return normalize_text(node.get_text(" ", strip=True)) if node is not None else ""


def _first_meta_content(soup: BeautifulSoup, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = soup.select_one(selector)
        if node is None:
            continue
        value = normalize_text(str(node.get("content", "")))
        if value:
            return value
    return ""


def _append_unique(blocks: list[str], value: str) -> None:
    value = normalize_text(value)
    if not value or CAPTION_OR_CREDIT_RE.match(value):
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
        # Nếu ô/li chứa một khối văn bản con thì chỉ lấy khối con để tránh lặp.
        if node.name in {"li", "th", "td", "blockquote", "div"} and node.select_one(TEXT_NODE_SELECTOR):
            continue
        value = _node_text(node)
        if not value or CAPTION_OR_CREDIT_RE.match(value):
            continue
        if not result or result[-1].casefold() != value.casefold():
            result.append(value)
    return result


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    payload = _news_json_ld(soup)
    author_markers = _author_names(payload)
    for node in soup.select(".nguontin, .source-time-art24h, .shortvid-auth-24h, .shortvid-source-24h"):
        value = _node_text(node)
        if value:
            author_markers.add(value.casefold())

    title = _node_text(
        soup.select_one("h1.clrTit")
        or soup.select_one("h1.c_title_short_video")
        or soup.select_one("h1")
    ) or _metadata_text(payload, "headline")
    sapo = _node_text(
        soup.select_one("h2#article_sapo")
        or soup.select_one("h2.cate-24h-foot-arti-deta-sum")
        or soup.select_one("h2.sapo")
        or soup.select_one(".box-more__sub-sum h2")
    )
    if not sapo:
        sapo = _metadata_text(payload, "description") or _first_meta_content(
            soup,
            ("meta[property='og:description']", "meta[name='description']"),
        )

    blocks: list[str] = []
    _append_unique(blocks, title)
    _append_unique(blocks, sapo)
    body = soup.select_one("article.cate-24h-foot-arti-deta-info") or soup.select_one("article.articleBody")
    if body is not None:
        for block in _body_blocks(body):
            _append_unique(blocks, block)
    if not blocks:
        raise CrawlError("Trang không có vùng nội dung bài 24H hợp lệ.")

    # Tên tác giả/nguồn của 24H thường là nút ngoài body; chỉ xóa đuôi khớp chính xác.
    while blocks and blocks[-1].casefold() in author_markers:
        blocks.pop()

    lines: list[str] = []
    for block in blocks:
        for sentence in split_vietnamese_sentences(block):
            folded = sentence.casefold()
            if folded in author_markers or CAPTION_OR_CREDIT_RE.match(sentence):
                continue
            if not lines or lines[-1].casefold() != folded:
                lines.append(sentence)
    if not lines:
        raise CrawlError("Không còn văn bản sau khi bỏ ảnh, video và tên tác giả.")
    return lines


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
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


def download_article_job(job: ArticleJob, overwrite: bool, limiter: RateLimiter) -> ArticleResult:
    if not overwrite and existing_text_is_conforming(job.target):
        return ArticleResult(url=job.url, skipped_files=1)
    try:
        html, final_url = fetch_html(worker_session(), job.url, limiter)
        final_parts = article_parts_from_url(final_url)
        if final_parts is None or f"c{final_parts[0]}a{final_parts[1]}" != job.article_id:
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
            "Tự đọc mục lớn/mục con của 24H và tải bài thành TXT: mỗi câu một dòng, "
            "không dòng trắng, chú thích ảnh/video hay tên tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        "--output-dir",
        dest="output_root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo 24H)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục; 0 = tải tới trang cuối do 24H công bố",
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
    parser.add_argument("--assigned-subcategory-name", action="append", help=argparse.SUPPRESS)
    parser.add_argument("--assigned-subcategory-url", action="append", help=argparse.SUPPRESS)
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
        help="Chỉ in cây chuyên mục 24H rồi thoát",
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
        raise CrawlError("--assigned-major-name và --assigned-major-url phải đi cùng nhau.")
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
                print(f"Cảnh báo: không thể cập nhật tiến trình worker: {exc}", file=sys.stderr)
                status_warning_emitted = True

    publish_status("Đang khởi động", force=True)
    limiter = RateLimiter(args.delay, shared_file=args.shared_rate_file)
    main_session = build_session()

    if args.assigned_major_name and args.assigned_major_url:
        assigned_subcategories = tuple(
            Section(normalize_text(name), normalize_24h_url(url))
            for name, url in zip(
                args.assigned_subcategory_name or [],
                args.assigned_subcategory_url or [],
                strict=True,
            )
        )
        majors = [
            MajorSection(
                normalize_text(args.assigned_major_name),
                normalize_24h_url(args.assigned_major_url),
                assigned_subcategories,
            )
        ]
        print(
            f"Đang xử lý mục được giao: {majors[0].name} "
            f"({len(sections_for_major(majors[0], args.subcategory))} mục con)",
            flush=True,
        )
    else:
        print("Đang đọc menu chuyên mục 24H...", flush=True)
        homepage_html, _ = fetch_html(main_session, BASE_URL, limiter)
        discovered = discover_navigation(homepage_html, limiter)
        if args.major_exact and args.major:
            exact_names = {fold_for_match(name) for name in args.major}
            majors = [major for major in discovered if fold_for_match(major.name) in exact_names]
        else:
            majors = [major for major in discovered if matches_filters(major.name, args.major)]

    if not majors:
        raise CrawlError("Không có mục lớn nào khớp bộ lọc --major.")
    section_count = sum(len(sections_for_major(major, args.subcategory)) for major in majors)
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
            f"bỏ qua {skipped_files} | đang tải/chờ {len(pending)} | lỗi bài {failed_articles}"
        )

    def record_completed(future: Future[ArticleResult]) -> None:
        nonlocal completed_articles, failed_articles, saved_files, skipped_files
        job = pending.pop(future)
        completed_articles += 1
        try:
            result = future.result()
        except Exception as exc:  # bảo vệ vòng crawl trước lỗi ngoài dự kiến
            failed_articles += 1
            errors.append(f"{job.url}\t{normalize_text(str(exc)) or exc.__class__.__name__}")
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
                    f"{section.name}: bắt đầu {section_index}/{len(sections)} | {download_status()}",
                    force=True,
                )
                print(f"[{major.name} > {section.name}] Quét và tải song song...", flush=True)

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
                                f"{section_name}: trang {page_number} | tìm {total_found} bài | {download_status()}"
                            )
                        job = ArticleJob(article_id, url, target)
                        pending[executor.submit(download_article_job, job, args.overwrite, limiter)] = job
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
        error_log = args.error_log.resolve() if args.error_log is not None else output_root / "_crawl_errors.txt"
        write_text_atomic(error_log, "\n".join(normalize_text(item) for item in errors) + "\n")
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
    """Chỉ xóa bytecode thuộc crawler 24H, không chạm crawler báo khác."""
    if os.environ.get("BAO24H_SKIP_CACHE_CLEANUP") == "1":
        return
    base_dir = Path(__file__).resolve().parent
    cache_dir = base_dir / "__pycache__"
    if cache_dir.is_dir():
        try:
            for pattern in ("bao24h_to_txt.*.pyc", "bao24h_parallel.*.pyc"):
                for item in cache_dir.glob(pattern):
                    item.unlink(missing_ok=True)
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError as exc:
            print(f"Cảnh báo: không thể xóa hết cache 24H: {normalize_text(str(exc))}", file=sys.stderr)
    workers_cache = base_dir / "bao24h_workers" / "__pycache__"
    if workers_cache.is_dir():
        try:
            for item in workers_cache.glob("*.pyc"):
                item.unlink(missing_ok=True)
            if not any(workers_cache.iterdir()):
                workers_cache.rmdir()
        except OSError as exc:
            print(f"Cảnh báo: không thể xóa cache worker 24H: {normalize_text(str(exc))}", file=sys.stderr)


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
