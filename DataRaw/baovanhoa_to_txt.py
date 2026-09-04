"""Thu thập bài từ Báo Văn Hóa theo chuyên mục và lưu văn bản TXT."""

from __future__ import annotations

import argparse
import hashlib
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
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urldefrag, urljoin, urlsplit, urlunsplit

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

HOME_URL = "https://baovanhoa.vn/"
BASE_URL = HOME_URL
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_ROOT = SCRIPT_DIR / "Báo Văn Hóa"
DEFAULT_CHECKPOINT_FILE = SCRIPT_DIR / "baovanhoa_workers" / "checkpoints" / "direct.json"
MAX_HTML_SIZE = 24 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
CHECKPOINT_VERSION = 1
STATUS_UPDATE_INTERVAL = 0.25

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

ALLOWED_HOSTS = {"baovanhoa.vn", "www.baovanhoa.vn"}
ARTICLE_ID_RE = re.compile(r"-(?P<article>\d+)\.html$", re.IGNORECASE)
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
    "canvas",
    ".content-image",
    ".image-caption",
    ".video-caption",
    "[class*='caption']",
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
    ".detail__credit",
    ".detail__author",
    ".detail__tools",
    ".detail__social",
    ".detail__tag",
    ".detail__comment",
    ".cms-ads",
    ".banner",
    ".related-news",
    ".article-related",
    ".box-related",
    "[class*='advert']",
    "[class*='social-tools']",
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
INLINE_PHOTO_CREDIT_RE = re.compile(
    r"(?:\s[-–—]\s*|\()Ảnh\s*:\s*", re.IGNORECASE
)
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
    article_id: str
    url: str
    saved_files: int = 0
    skipped_files: int = 0
    error: str = ""


class RateLimiter:
    """Giãn request giữa luồng và có thể dùng chung giữa nhiều process."""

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


class CheckpointStore:
    """Checkpoint JSON atomic; mỗi worker sở hữu riêng một file."""

    def __init__(self, path: Path, output_root: Path, *, reset: bool = False) -> None:
        self.path = path.resolve()
        self.output_root = output_root.resolve()
        if self.path.parent.is_dir():
            for stale in self.path.parent.glob(f".{self.path.name}.*.tmp"):
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass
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
                "Checkpoint thuộc thư mục đầu ra khác. Dùng --reset-checkpoint "
                "hoặc chọn lại đúng --output-root."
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
        raise CrawlError(f"URL ra ngoài Báo Văn Hóa: {url}")
    return urlunsplit(("https", "baovanhoa.vn", parsed.path or "/", parsed.query, ""))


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
                    raise CrawlError(f"Trang vượt giới hạn dung lượng: {normalized_url}")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_HTML_SIZE:
                        raise CrawlError(f"Trang vượt giới hạn dung lượng: {normalized_url}")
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
                    raise CrawlError(f"Báo Văn Hóa trả về trang chặn: {normalized_url}")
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
    article_id = article_id_from_url(url)
    if article_id is None:
        return None
    parsed = urlsplit(url)
    return urlunsplit(("https", "baovanhoa.vn", parsed.path, "", "")), article_id


def article_filename(url: str, article_id: str) -> str:
    raw_stem = Path(unquote(urlsplit(url).path)).stem
    suffix = f"-{article_id}"
    raw_stem = re.sub(re.escape(suffix) + r"$", "", raw_stem, flags=re.IGNORECASE)
    stem = safe_name(raw_stem, "bai-bao", max_length=180 - len(suffix)).rstrip(" .-")
    return f"{stem or 'bai-bao'}{suffix}.txt"


def _section_from_anchor(anchor: Tag, base_url: str) -> Section | None:
    href = normalize_text(str(anchor.get("href", "")))
    name = normalize_text(anchor.get_text(" ", strip=True))
    if not href or not name or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    try:
        url = normalize_official_url(href, base_url)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    if article_id_from_url(url) is not None or not parsed.path.endswith("/"):
        return None
    if parsed.path == "/":
        return None
    return Section(name=name, url=urlunsplit(("https", "baovanhoa.vn", parsed.path, "", "")))


def _parse_navigation(homepage_html: bytes) -> list[MajorSection]:
    soup = BeautifulSoup(homepage_html, "html.parser")
    menus = soup.select("header ul.nav")
    if not menus:
        return []
    menu = max(menus, key=lambda node: len(node.find_all("li", recursive=False)))
    majors: list[MajorSection] = []
    seen_major_urls: set[str] = set()
    for item in menu.find_all("li", recursive=False):
        anchor = item.find("a", href=True, recursive=False)
        if anchor is None:
            continue
        major = _section_from_anchor(anchor, HOME_URL)
        if major is None or major.url in seen_major_urls:
            continue
        children: list[Section] = []
        seen_child_urls = {major.url}
        for child_anchor in item.select(":scope > ul.nav-sub a[href]"):
            child = _section_from_anchor(child_anchor, major.url)
            if child is None or child.url in seen_child_urls:
                continue
            seen_child_urls.add(child.url)
            children.append(child)
        majors.append(MajorSection(major.name, major.url, tuple(children)))
        seen_major_urls.add(major.url)
    return majors


def discover_navigation(
    session: requests.Session, limiter: RateLimiter
) -> list[MajorSection]:
    homepage_html, _ = fetch_html(session, HOME_URL, limiter)
    majors = _parse_navigation(homepage_html)
    if len(majors) < 15:
        raise CrawlError(
            "Thanh chuyên mục Báo Văn Hóa không còn đúng cấu trúc dự kiến "
            f"(chỉ đọc được {len(majors)} mục lớn)."
        )
    return majors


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


def _article_links_from_html(html: bytes, base_url: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    anchors = soup.select(".col-12.col-lg-9 article.story a[href]")
    if not anchors:
        anchors = soup.select("main article.story a[href]")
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


def _page_number(url: str) -> int:
    raw = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def _next_page_url(html: bytes, current_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    current_page = _page_number(current_url)
    current_path = urlsplit(current_url).path.rstrip("/") + "/"
    candidates: list[tuple[int, str]] = []
    for anchor in soup.select(
        ".pagination a.next[href], #nextControl[href], "
        ".pagination a[href], a[rel~='next'][href]"
    ):
        try:
            candidate = normalize_official_url(str(anchor.get("href", "")), current_url)
        except CrawlError:
            continue
        parsed = urlsplit(candidate)
        if parsed.path.rstrip("/") + "/" != current_path:
            continue
        page = _page_number(candidate)
        if page <= current_page:
            continue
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
            if any(
                str(item).casefold() in {"newsarticle", "article"} for item in kinds
            ):
                return value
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
    # Một số phóng sự ảnh đặt nhãn của cụm ảnh trong <p> ngay trước hàng
    # <figure>. Đây là chữ dẫn ảnh, không phải nội dung bài cần lưu.
    for node in list(clone.select("p, h2, h3, h4")):
        next_node = node.find_next_sibling()
        if (
            isinstance(next_node, Tag)
            and next_node.name == "figure"
            and _node_text(node).endswith(":")
        ):
            node.decompose()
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
    title_node = soup.select_one("h1.detail__title")
    if title_node is None:
        raise CrawlError("Trang không phải bài viết hợp lệ của Báo Văn Hóa.")
    payload = _news_json_ld(soup)
    author_markers = _author_names(payload)
    for node in soup.select(".detail__author, [data-role='author']"):
        value = _node_text(node)
        if value:
            author_markers.add(value.casefold())

    subtitle = _node_text(soup.select_one(".detail__title--sub"))
    title = _node_text(title_node) or _metadata_text(payload, "headline")
    if subtitle and not title.casefold().startswith(subtitle.casefold()):
        title = normalize_text(f"{subtitle} {title}")
    sapo = _node_text(soup.select_one(".detail__summary"))
    if not sapo:
        sapo = _metadata_text(payload, "description")
    body = soup.select_one("#abody") or soup.select_one(".detail__content")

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
    return bool(lines) and all(
        line
        and line == line.strip()
        and not CAPTION_OR_CREDIT_RE.match(line)
        and not BYLINE_OR_SOURCE_RE.match(line)
        for line in lines
    )


def download_article_job(
    job: ArticleJob, overwrite: bool, limiter: RateLimiter
) -> ArticleResult:
    if not overwrite and existing_text_is_conforming(job.target):
        return ArticleResult(job.article_id, job.url, skipped_files=1)
    try:
        html, final_url = fetch_html(worker_session(), job.url, limiter)
        if article_id_from_url(final_url) != job.article_id:
            raise CrawlError(f"Bài chuyển sang URL không đúng mã ban đầu: {final_url}")
        lines = extract_article_lines(html)
        content = "\n".join(line for line in lines if line.strip()) + "\n"
        if "\n\n" in content:
            raise CrawlError("Bộ tách câu tạo ra dòng trắng ngoài ý muốn.")
        write_text_atomic(job.target, content)
        return ArticleResult(job.article_id, job.url, saved_files=1)
    except (CrawlError, OSError, requests.RequestException) as exc:
        return ArticleResult(
            job.article_id, job.url, error=normalize_text(str(exc))
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự đọc mục lớn/mục con của Báo Văn Hóa và tải bài thành TXT. "
            "Checkpoint giúp tiếp tục sau khi dừng hoặc tắt máy."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo Văn Hóa)",
    )
    parser.add_argument(
        "--checkpoint-file",
        type=Path,
        default=DEFAULT_CHECKPOINT_FILE,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--reset-checkpoint",
        action="store_true",
        help="Bỏ checkpoint cũ và quét lại từ trang đầu",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục; 0 = quét đến hết",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=0,
        help="Số bài tối đa mỗi mục trong lần chạy; 0 = không giới hạn",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Số bài tải đồng thời trong worker, từ 1 đến 24",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Khoảng cách tối thiểu giữa các request, tính bằng giây",
    )
    parser.add_argument("--shared-rate-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--major", action="append", help="Chỉ tải mục lớn khớp tên")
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
        "--subcategory", action="append", help="Chỉ tải mục con khớp tên"
    )
    parser.add_argument("--overwrite", action="store_true", help="Ghi đè TXT đã có")
    parser.add_argument("--error-log", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--status-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--list-sections", action="store_true", help="Chỉ in cây chuyên mục rồi thoát"
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0:
        raise CrawlError("--pages không được âm; dùng 0 để quét đến hết.")
    if args.max_articles < 0:
        raise CrawlError("--max-articles không được âm.")
    if not 1 <= args.workers <= 24:
        raise CrawlError("--workers phải từ 1 đến 24.")
    if not math.isfinite(args.delay) or args.delay < 0:
        raise CrawlError("--delay phải là số hữu hạn không âm.")
    assigned_name = bool(args.assigned_major_name)
    assigned_url = bool(args.assigned_major_url)
    if assigned_name != assigned_url:
        raise CrawlError(
            "--assigned-major-name và --assigned-major-url phải đi cùng nhau."
        )
    names = args.assigned_subcategory_name or []
    urls = args.assigned_subcategory_url or []
    if len(names) != len(urls):
        raise CrawlError("Số tên và URL mục con được gán phải bằng nhau.")
    if names and not assigned_name:
        raise CrawlError("Mục con được gán phải đi cùng mục lớn được gán.")


def crawl(args: argparse.Namespace) -> int:
    validate_args(args)
    status_file = args.status_file.resolve() if args.status_file is not None else None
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
                print(
                    f"Cảnh báo: không thể cập nhật tiến trình worker: {exc}",
                    file=sys.stderr,
                )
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
            print("Đang đọc toàn bộ menu Báo Văn Hóa...", flush=True)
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
        saved_files = 0
        skipped_files = 0
        failed_articles = 0
        completed_articles = 0
        discovered_articles = 0
        pages_completed_this_run = 0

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
                except Exception as exc:  # bảo vệ checkpoint trước lỗi ngoài dự kiến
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
                checkpoint.save()
                publish_status(
                    f"{label} | xử lý {completed_articles} | lưu {saved_files} | "
                    f"bỏ qua {skipped_files} | lỗi {failed_articles} | "
                    f"checkpoint {checkpoint.path.name}"
                )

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
                        retry_jobs: list[ArticleJob] = []
                        for article_id, raw_url in list(pending.items()):
                            if not isinstance(article_id, str) or not isinstance(raw_url, str):
                                pending.pop(article_id, None)
                                continue
                            retry_jobs.append(
                                ArticleJob(
                                    article_id,
                                    raw_url,
                                    folder / article_filename(raw_url, article_id),
                                )
                            )
                        if retry_jobs:
                            print(
                                f"[{major.name} > {section.name}] "
                                f"Tải lại {len(retry_jobs)} bài dang dở từ checkpoint.",
                                flush=True,
                            )
                            process_jobs(executor, retry_jobs, state, section.name)
                        checkpoint.save()

                    if bool(state.get("complete")):
                        remaining = len(pending)
                        print(
                            f"[{major.name} > {section.name}] Đã quét xong theo "
                            f"checkpoint; còn {remaining} bài lỗi chờ lần sau.",
                            flush=True,
                        )
                        continue

                    cursor = normalize_text(str(state.get("cursor_url") or section.url))
                    start_pages = int(state.get("pages_completed") or 0)
                    pages_this_section = 0
                    found_this_section = 0
                    while cursor:
                        if args.pages and pages_this_section >= args.pages:
                            break
                        if args.max_articles and found_this_section >= args.max_articles:
                            break
                        requested_url = normalize_official_url(cursor, section.url)
                        page_display = _page_number(requested_url)
                        publish_status(
                            f"{section.name}: đang quét trang {page_display} | "
                            f"đã lưu {saved_files} | checkpoint {checkpoint.path.name}",
                            force=True,
                        )
                        try:
                            html, final_url = fetch_html(session, requested_url, limiter)
                        except (CrawlError, OSError, requests.RequestException) as exc:
                            errors.append(f"{requested_url}\t{normalize_text(str(exc))}")
                            break
                        # Trang vượt cuối thường bị chuyển về trang đầu; không xử lý lặp.
                        if _page_number(requested_url) > 1 and _page_number(final_url) == 1:
                            state["complete"] = True
                            state["cursor_url"] = ""
                            checkpoint.save()
                            break

                        articles = _article_links_from_html(html, final_url)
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
                        next_url = _next_page_url(html, final_url)
                        if not articles:
                            if next_url is not None:
                                errors.append(
                                    f"{requested_url}\tTrang có nút tiếp nhưng không đọc được bài."
                                )
                            else:
                                state["complete"] = True
                                state["cursor_url"] = ""
                                checkpoint.save()
                            break

                        page_truncated = False
                        if args.max_articles:
                            remaining_limit = args.max_articles - found_this_section
                            missing_articles = [
                                (url, article_id)
                                for url, article_id in articles
                                if not existing_text_is_conforming(
                                    folder / article_filename(url, article_id)
                                )
                            ]
                            page_truncated = len(missing_articles) > remaining_limit
                            articles_to_process = missing_articles[:remaining_limit]
                        else:
                            articles_to_process = articles
                        found_this_section += len(articles_to_process)
                        discovered_articles += len(articles_to_process)

                        # Ghi toàn bộ bài vào pending trước khi tải. Nếu mất điện ngay
                        # sau đây, lần chạy kế tiếp vẫn biết chính xác bài nào dang dở.
                        for url, article_id in articles_to_process:
                            pending[article_id] = url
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
                                f"{section.name}: trang {page_display}",
                            )

                        if page_truncated:
                            # Giữ nguyên cursor ở trang hiện tại. Lần chạy sau các
                            # TXT đã có được bỏ qua và phần còn lại của trang tiếp tục.
                            state["cursor_url"] = requested_url
                            checkpoint.save()
                            print(
                                f"  {section.name}: đã đạt giới hạn của lượt chạy; "
                                "checkpoint giữ tại trang hiện tại.",
                                flush=True,
                            )
                            break

                        fingerprints.append(fingerprint)
                        state["pages_completed"] = start_pages + pages_this_section + 1
                        pages_this_section += 1
                        pages_completed_this_run += 1
                        if next_url is None:
                            state["complete"] = True
                            state["cursor_url"] = ""
                            cursor = ""
                        else:
                            state["cursor_url"] = next_url
                            cursor = next_url
                        checkpoint.save()
                        print(
                            f"  {section.name}: xong trang {page_display}, "
                            f"{len(articles_to_process)} bài cần xử lý; checkpoint đã lưu.",
                            flush=True,
                        )

        if errors:
            error_log = (
                args.error_log.resolve()
                if args.error_log is not None
                else output_root / "_crawl_errors.txt"
            )
            write_text_atomic(error_log, "\n".join(errors) + "\n")
            print(f"Chi tiết lỗi: {error_log}")
        elif args.error_log is not None:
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
    """Chỉ xóa bytecode thuộc crawler Báo Văn Hóa."""
    if os.environ.get("BAOVANHOA_SKIP_CACHE_CLEANUP") == "1":
        return
    cache_dir = SCRIPT_DIR / "__pycache__"
    if cache_dir.is_dir():
        for pattern in ("baovanhoa_to_txt.*.pyc", "baovanhoa_parallel.*.pyc"):
            for item in cache_dir.glob(pattern):
                try:
                    item.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError:
            pass
    workers_cache = SCRIPT_DIR / "baovanhoa_workers" / "__pycache__"
    if workers_cache.is_dir():
        for item in workers_cache.glob("*.pyc"):
            try:
                item.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            if not any(workers_cache.iterdir()):
                workers_cache.rmdir()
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
