"""Thu thập bài Báo Mới theo mục lớn/mục con và lưu thành TXT."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

try:
    import msvcrt
except ImportError:  # pragma: no cover - chỉ dùng trên Windows.
    msvcrt = None

try:
    import fcntl
except ImportError:  # pragma: no cover - chỉ dùng trên Unix.
    fcntl = None


sys.dont_write_bytecode = True

BASE_URL = "https://baomoi.com/"
MAX_HTML_SIZE = 20 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
STATUS_UPDATE_INTERVAL = 0.25
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo Mới"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
# Báo Mới hiện trả menu Chuyên mục SSR đầy đủ cho bot tìm kiếm, còn HTML dành cho
# trình duyệt chỉ có một phần menu để JavaScript hydrate. Chỉ request đọc menu dùng UA này.
NAVIGATION_USER_AGENT = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)
CURL_MARKER = b"\n__BAOMOI_CURL_META_7F48A0D2__"

ARTICLE_ID_RE = re.compile(r"-c(\d+)\.epi$", re.IGNORECASE)
INVALID_WINDOWS_CHARS_RE = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}

MEDIA_SELECTORS = (
    ".image-wrapper",
    ".body-image",
    ".video-wrapper",
    ".media-caption",
    "figure",
    "figcaption",
    "picture",
    "img",
    "video",
    "audio",
    "source",
    "iframe",
)
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    ".body-author",
    ".article-source",
    ".related-news",
    "[class*='related']",
    "[class*='advert']",
    "[class*='social']",
    "[class*='share']",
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
    r"\b(?:[a-z0-9-]+\.)+(?:com|vn|org|net|edu|gov|io|co)\b",
    re.IGNORECASE,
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
MEDIA_CREDIT_RE = re.compile(
    r"^(?:ảnh|photo|video|clip|nguồn(?:\s+hình)?\s+ảnh)\s*:", re.IGNORECASE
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


@dataclass(frozen=True)
class CurlFetcher:
    executable: str
    user_agent: str = USER_AGENT


class RateLimiter:
    """Giãn thời điểm bắt đầu request giữa cả luồng lẫn các worker."""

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
                self._next_request = max(
                    self._next_request, time.monotonic() + seconds
                )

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
                    msvcrt.locking(  # type: ignore[attr-defined]
                        handle.fileno(), msvcrt.LK_NBLCK, 1
                    )
                    return
                except OSError:
                    time.sleep(0.005)
        elif fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)  # type: ignore[attr-defined]

    @staticmethod
    def _release_file_lock(handle: object) -> None:
        if msvcrt is not None:
            handle.seek(0)  # type: ignore[attr-defined]
            msvcrt.locking(  # type: ignore[attr-defined]
                handle.fileno(), msvcrt.LK_UNLCK, 1
            )
        elif fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]


_thread_local = threading.local()


def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def build_session(user_agent: str = USER_AGENT) -> CurlFetcher:
    executable = shutil.which("curl.exe") or shutil.which("curl")
    if executable is None:
        raise CrawlError(
            "Không tìm thấy curl/curl.exe. Windows 10/11 thường đã có sẵn curl.exe."
        )
    return CurlFetcher(executable=executable, user_agent=user_agent)


def worker_session() -> CurlFetcher:
    fetcher = getattr(_thread_local, "fetcher", None)
    if fetcher is None:
        fetcher = build_session()
        _thread_local.fetcher = fetcher
    return fetcher


def normalize_text(value: str) -> str:
    value = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()
    value = re.sub(r"\s+([,.;:!?%…\)\]\}”’])", r"\1", value)
    value = re.sub(r"([\(\[\{“‘])\s+", r"\1", value)
    return value


def is_official_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host == "baomoi.com" or host.endswith(".baomoi.com")


def normalize_baomoi_url(raw_url: str, base_url: str = BASE_URL) -> str:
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
        raise CrawlError(f"URL chuyển ra ngoài hệ thống baomoi.com: {url}")
    return urlunsplit(
        (parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def _curl_once(fetcher: CurlFetcher, url: str) -> tuple[bytes, int, str, str, str]:
    command = [
        fetcher.executable,
        "--silent",
        "--show-error",
        "--location",
        "--max-redirs",
        "5",
        "--proto",
        "=http,https",
        "--proto-redir",
        "=http,https",
        "--compressed",
        "--connect-timeout",
        "10",
        "--max-time",
        "45",
        "--user-agent",
        fetcher.user_agent,
        "--header",
        "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "--header",
        "Accept-Language: vi-VN,vi;q=0.9,en;q=0.7",
        "--header",
        "Referer: https://baomoi.com/",
        "--write-out",
        "\\n__BAOMOI_CURL_META_7F48A0D2__%{http_code}\\t%{url_effective}\\t%{content_type}",
        url,
    ]
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        timeout=55,
        creationflags=creation_flags,
    )
    if CURL_MARKER not in result.stdout:
        stderr = result.stderr.decode("utf-8", errors="replace")
        message = normalize_text(stderr) or f"curl kết thúc với mã {result.returncode}"
        raise CrawlError(message)
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace")
        message = normalize_text(stderr) or f"curl kết thúc với mã {result.returncode}"
        raise CrawlError(message)
    body, metadata = result.stdout.rsplit(CURL_MARKER, 1)
    parts = metadata.decode("utf-8", errors="replace").strip("\r\n").split("\t")
    if len(parts) < 2 or not parts[0].isdigit():
        raise CrawlError(f"curl trả metadata không hợp lệ cho {url}")
    content_type = parts[2] if len(parts) > 2 else ""
    stderr = result.stderr.decode("utf-8", errors="replace")
    return body, int(parts[0]), parts[1], content_type, stderr


def fetch_html(
    fetcher: CurlFetcher, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    normalized_url = normalize_baomoi_url(url)
    last_error = ""
    for attempt in range(MAX_FETCH_ATTEMPTS):
        limiter.wait()
        try:
            body, status, effective_url, content_type, stderr = _curl_once(
                fetcher, normalized_url
            )
        except (CrawlError, OSError, subprocess.SubprocessError) as exc:
            last_error = normalize_text(str(exc))
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise CrawlError(
                    f"Không tải được {normalized_url}: {last_error}"
                ) from exc
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
            continue
        if status in RETRY_STATUS_CODES and attempt + 1 < MAX_FETCH_ATTEMPTS:
            wait_seconds = float(min(2**attempt, 8))
            if status == 429:
                limiter.penalize(max(1.0, wait_seconds))
            else:
                time.sleep(wait_seconds + random.uniform(0.0, 0.25))
            continue
        if status < 200 or status >= 300:
            detail = normalize_text(stderr)
            suffix = f" ({detail})" if detail else ""
            raise CrawlError(f"HTTP {status} khi tải {normalized_url}{suffix}")
        final_url = normalize_baomoi_url(effective_url or normalized_url)
        if content_type and "html" not in content_type.lower():
            raise CrawlError(
                f"Phản hồi không phải HTML ({content_type}): {normalized_url}"
            )
        if len(body) > MAX_HTML_SIZE:
            raise CrawlError(
                f"Trang HTML lớn hơn {MAX_HTML_SIZE // 1024 // 1024} MB: {normalized_url}"
            )
        return body, final_url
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
    return match.group(1) if match else None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_baomoi_url(raw_url, base_url)
    except CrawlError:
        return None
    article_id = article_id_from_url(url)
    if article_id is None:
        return None
    parsed = urlsplit(url)
    clean_url = urlunsplit(("https", "baomoi.com", parsed.path, "", ""))
    return clean_url, article_id


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-c{article_id}"
    raw_stem = re.sub(re.escape(suffix) + r"$", "", raw_stem, flags=re.IGNORECASE)
    base_limit = 180 - len(suffix)
    stem = safe_name(raw_stem, "bai-bao", max_length=base_limit).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = str(anchor.get("href", "")).strip()
    if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    try:
        url = normalize_baomoi_url(href, base_url)
    except CrawlError:
        return None
    name = normalize_text(anchor.get_text(" ", strip=True))
    if not name:
        return None
    return Section(name=name, url=url)


def _parse_navigation_menu(homepage_html: bytes) -> list[MajorSection]:
    soup = BeautifulSoup(homepage_html, "html.parser")
    menu = soup.select_one(".navbar-menu-full .columns > .column:first-child")
    if menu is None:
        menu = soup.select_one(".navbar-menu-full")
    if menu is None:
        return []

    majors: list[MajorSection] = []
    seen_major_urls: set[str] = set()
    for item in menu.select("li.parent-category"):
        anchor = item.find("a", href=True, recursive=False)
        if anchor is None:
            continue
        major = _section_from_anchor(anchor, BASE_URL)
        if major is None or major.url in seen_major_urls:
            continue
        # Tiện ích là các công cụ xổ số/vàng/thời tiết/lịch, không phải kho bài báo.
        if urlsplit(major.url).path.rstrip("/").casefold() == "/tien-ich.epi":
            continue

        subcategories: list[Section] = []
        seen_sub_urls: set[str] = set()
        child_list = item.find("ul", recursive=False)
        if child_list is not None:
            for child_item in child_list.find_all("li", recursive=False):
                child_anchor = child_item.find("a", href=True, recursive=False)
                if child_anchor is None:
                    child_anchor = child_item.find("a", href=True)
                if child_anchor is None:
                    continue
                child = _section_from_anchor(child_anchor, major.url)
                if child is None or child.url in seen_sub_urls:
                    continue
                subcategories.append(child)
                seen_sub_urls.add(child.url)

        majors.append(
            MajorSection(
                name=major.name,
                url=major.url,
                subcategories=tuple(subcategories),
            )
        )
        seen_major_urls.add(major.url)
    return majors


def discover_navigation(
    homepage_html: bytes, limiter: RateLimiter
) -> list[MajorSection]:
    """Đọc menu Chuyên mục; tự lấy bản SSR đầy đủ khi HTML trình duyệt bị rút gọn."""
    majors = _parse_navigation_menu(homepage_html)
    if len(majors) >= 10:
        return majors
    navigation_html, _ = fetch_html(
        build_session(NAVIGATION_USER_AGENT), BASE_URL, limiter
    )
    majors = _parse_navigation_menu(navigation_html)
    if len(majors) < 10:
        raise CrawlError(
            "Menu Chuyên mục Báo Mới không còn đúng cấu trúc dự kiến "
            f"(chỉ đọc được {len(majors)} mục lớn)."
        )
    return majors


def sections_for_major(
    major: MajorSection, subcategory_filters: list[str] | None
) -> list[Section]:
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


def extract_listing_articles(
    html: bytes, base_url: str
) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    result: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    # Chỉ lấy link trong thẻ tin của danh sách chính; không gom bài từ sidebar,
    # chủ đề nóng hoặc khối gợi ý rồi lưu nhầm vào chuyên mục đang quét.
    for anchor in soup.select(".bm-card a[href]"):
        canonical = canonical_article_url(str(anchor.get("href", "")), base_url)
        if canonical is None:
            continue
        url, article_id = canonical
        if article_id in seen_ids:
            continue
        result.append((url, article_id))
        seen_ids.add(article_id)
    return result


def extract_next_listing_url(html: bytes, base_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.select(".load-more a[href], a.load-more[href]"):
        if fold_for_match(anchor.get_text(" ", strip=True)) != "xem them":
            continue
        try:
            next_url = normalize_baomoi_url(str(anchor.get("href", "")), base_url)
        except CrawlError:
            continue
        if article_id_from_url(next_url) is None:
            return next_url
    return None


def collect_section_articles(
    fetcher: CurlFetcher,
    section: Section,
    *,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
    on_articles: Callable[[list[tuple[str, str]], int, int], None] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    collected: list[tuple[str, str]] = []
    seen_article_ids: set[str] = set()
    seen_listing_urls: set[str] = set()
    errors: list[str] = []
    current_url: str | None = section.url
    page_index = 0
    consecutive_empty = 0

    while current_url is not None:
        if max_pages and page_index >= max_pages:
            break
        if current_url in seen_listing_urls:
            break
        seen_listing_urls.add(current_url)
        page_index += 1
        if on_progress is not None:
            on_progress(
                f"{section.name}: đang quét trang {page_index} | tìm {len(collected)} bài"
            )
        try:
            html, final_url = fetch_html(fetcher, current_url, limiter)
        except (CrawlError, OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{current_url}\t{normalize_text(str(exc))}")
            break

        page_articles = extract_listing_articles(html, final_url)
        new_articles: list[tuple[str, str]] = []
        for url, article_id in page_articles:
            if article_id in seen_article_ids:
                continue
            if max_articles and len(collected) >= max_articles:
                break
            seen_article_ids.add(article_id)
            collected.append((url, article_id))
            new_articles.append((url, article_id))

        if on_articles is not None and new_articles:
            on_articles(new_articles, page_index, len(collected))
        consecutive_empty = consecutive_empty + 1 if not new_articles else 0
        if on_progress is not None:
            on_progress(
                f"{section.name}: trang {page_index} +{len(new_articles)} bài | "
                f"tổng {len(collected)}"
            )
        if max_articles and len(collected) >= max_articles:
            break

        next_url = extract_next_listing_url(html, final_url)
        if next_url is None or consecutive_empty >= 2:
            break
        current_url = next_url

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


def _html_fragment_text(value: object) -> str:
    if value is None:
        return ""
    soup = BeautifulSoup(str(value), "html.parser")
    return normalize_text(soup.get_text(" ", strip=True))


def _find_content_payload(payload: object) -> dict[str, object] | None:
    if isinstance(payload, dict):
        if "title" in payload and isinstance(payload.get("bodys"), list):
            return payload
        for value in payload.values():
            found = _find_content_payload(value)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_content_payload(value)
            if found is not None:
                return found
    return None


def _extract_from_next_data(soup: BeautifulSoup) -> tuple[list[str], bool]:
    script = soup.select_one("script#__NEXT_DATA__")
    if script is None:
        return [], False
    raw_json = script.string or script.get_text()
    if not raw_json.strip():
        return [], False
    try:
        payload = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return [], False
    content = _find_content_payload(payload)
    if content is None:
        return [], False

    blocks: list[str] = []
    title = _html_fragment_text(content.get("title"))
    description = _html_fragment_text(content.get("description"))
    if title:
        blocks.append(title)
    if description and description.casefold() not in {item.casefold() for item in blocks}:
        blocks.append(description)

    accepted_body_count = 0
    bodys = content.get("bodys")
    if isinstance(bodys, list):
        for item in bodys:
            if not isinstance(item, dict):
                continue
            if str(item.get("type", "")).casefold() != "text":
                continue
            subtype = str(item.get("subType", "")).casefold().replace("_", "-")
            if "caption" in subtype or "author" in subtype:
                continue
            block = _html_fragment_text(item.get("content"))
            if not block or MEDIA_CREDIT_RE.match(block):
                continue
            if not blocks or block.casefold() != blocks[-1].casefold():
                blocks.append(block)
                accepted_body_count += 1
    return blocks, accepted_body_count > 0


def _extract_from_dom(soup: BeautifulSoup) -> list[str]:
    title_node = soup.select_one("article.content-main > h1") or soup.select_one("h1")
    sapo_node = soup.select_one("article.content-main > h3.sapo") or soup.select_one(
        "h3.sapo"
    )
    blocks: list[str] = []
    for node in (title_node, sapo_node):
        if node is None:
            continue
        value = normalize_text(node.get_text(" ", strip=True))
        if value and value.casefold() not in {item.casefold() for item in blocks}:
            blocks.append(value)

    original_body = soup.select_one("article.content-main .content-body") or soup.select_one(
        ".content-body"
    )
    if original_body is None:
        return blocks
    clone_soup = BeautifulSoup(str(original_body), "html.parser")
    body = clone_soup.select_one(".content-body") or clone_soup
    for selector in MEDIA_SELECTORS + NOISE_SELECTORS:
        for node in body.select(selector):
            node.decompose()
    for node in body.select(TEXT_NODE_SELECTOR):
        value = normalize_text(node.get_text(" ", strip=True))
        if not value or MEDIA_CREDIT_RE.match(value):
            continue
        if not blocks or value.casefold() != blocks[-1].casefold():
            blocks.append(value)
    return blocks


def extract_article_lines(html: bytes) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    json_blocks, used_next_data = _extract_from_next_data(soup)
    blocks = json_blocks
    if not used_next_data:
        blocks = _extract_from_dom(soup) or json_blocks
    if not blocks:
        raise CrawlError("Trang không có vùng nội dung bài Báo Mới hợp lệ.")

    lines: list[str] = []
    for block in blocks:
        for sentence in split_vietnamese_sentences(block):
            if sentence and (not lines or sentence.casefold() != lines[-1].casefold()):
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
            raise CrawlError(
                "Bài đã chuyển sang trang nguồn/rút gọn, không còn toàn văn Báo Mới: "
                f"{final_url}"
            )
        lines = extract_article_lines(html)
        content = "\n".join(line for line in lines if line.strip()) + "\n"
        if "\n\n" in content:
            raise CrawlError("Bộ tách câu tạo ra dòng trắng ngoài ý muốn.")
        write_text_atomic(job.target, content)
        return ArticleResult(url=job.url, saved_files=1)
    except (CrawlError, OSError, subprocess.SubprocessError) as exc:
        return ArticleResult(url=job.url, error=normalize_text(str(exc)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự đọc các mục Báo Mới và tải toàn bộ mục con; mỗi câu nằm trên một "
            "dòng TXT, không có dòng trắng, chú thích ảnh/video hoặc tên tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo Mới)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang HTML tối đa mỗi mục; 0 = theo Xem thêm đến hết",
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
        help="Số bài tải đồng thời, từ 1 đến 16",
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
        help="Chỉ in cây chuyên mục Báo Mới rồi thoát",
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0:
        raise CrawlError("--pages không được âm; dùng 0 để quét đến hết.")
    if args.max_articles < 0:
        raise CrawlError("--max-articles không được âm.")
    if not 1 <= args.workers <= 16:
        raise CrawlError("--workers phải từ 1 đến 16.")
    if not math.isfinite(args.delay) or args.delay < 0:
        raise CrawlError("--delay phải là số hữu hạn không âm.")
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
    main_fetcher = build_session()

    if args.assigned_major_name and args.assigned_major_url:
        assigned_subcategories = tuple(
            Section(name=normalize_text(name), url=normalize_baomoi_url(url))
            for name, url in zip(
                args.assigned_subcategory_name or [],
                args.assigned_subcategory_url or [],
                strict=True,
            )
        )
        majors = [
            MajorSection(
                name=normalize_text(args.assigned_major_name),
                url=normalize_baomoi_url(args.assigned_major_url),
                subcategories=assigned_subcategories,
            )
        ]
        print(
            f"Đang xử lý mục được giao: {majors[0].name} "
            f"({len(sections_for_major(majors[0], args.subcategory))} mục con)"
        )
    else:
        print("Đang đọc menu Chuyên mục Báo Mới...")
        homepage_html, _ = fetch_html(main_fetcher, BASE_URL, limiter)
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
                    main_fetcher,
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
    """Chỉ xóa bytecode mang tên Báo Mới, không chạm crawler báo khác."""
    if os.environ.get("BAOMOI_SKIP_CACHE_CLEANUP") == "1":
        return
    cache_dir = Path(__file__).resolve().parent / "__pycache__"
    if not cache_dir.is_dir():
        return
    try:
        for pattern in ("baomoi_to_txt.*.pyc", "baomoi_parallel.*.pyc"):
            for item in cache_dir.glob(pattern):
                item.unlink(missing_ok=True)
        if not any(cache_dir.iterdir()):
            cache_dir.rmdir()
    except OSError as exc:
        print(
            f"Cảnh báo: không thể xóa hết cache Báo Mới: {normalize_text(str(exc))}",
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
        except (CrawlError, OSError, subprocess.SubprocessError) as exc:
            print(f"Lỗi: {normalize_text(str(exc))}", file=sys.stderr)
            return 1
    finally:
        cleanup_python_cache()


if __name__ == "__main__":
    raise SystemExit(main())
