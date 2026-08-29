"""Thu thập bài báo VietnamNet theo cây mục lớn/mục nhỏ và lưu thành TXT."""

from __future__ import annotations

import argparse
import os
import random
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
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


BASE_URL = "https://vietnamnet.vn/"
MAIN_HOSTS = {"vietnamnet.vn", "www.vietnamnet.vn"}
MAX_HTML_SIZE = 20 * 1024 * 1024
MAX_FETCH_ATTEMPTS = 4
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
RECOVERY_REQUEST_SPACING = 0.05
STATUS_UPDATE_INTERVAL = 0.25
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "Báo VietnamNet"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 VietnamNetTextCollector/1.0"
)

ARTICLE_CONTAINER_SELECTORS = (
    ".maincontent",
    "#maincontent",
    "[itemprop='articleBody']",
    ".content-detail-body",
    ".article-content",
    ".main-content",
)

NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "iframe",
    "form",
    "button",
    ".article-detail-author",
    "[rel~='author']",
    "[itemprop='author']",
    "[class*='author']",
    ".ck-cms-insert-neww-group",
    ".ck-cms-insert-news",
    ".ck-cms-wiki-news-full",
    ".vnn-template-noneditable",
    ".inner-article",
    ".articles-edit",
    ".insert-wiki-content",
    ".insert-wiki-title",
    ".insert-wiki-description",
    ".related-news",
    ".related_news",
    ".box-related-news",
    ".box-tin-lien-quan",
    ".box-tinlienquan",
    ".social-share",
    ".share-social",
    ".vnn-recommend",
    ".banner-ads",
    ".advertisement",
    ".adsbygoogle",
    "[id^='google_ads']",
    "[data-vnnembedtype='article']",
)

# Xóa cả node media, vì chú thích/credit ảnh thường nằm trong chính figure.
# Không bao giờ đọc thuộc tính alt/title của img nên text ảnh cũng không lọt vào TXT.
MEDIA_SELECTORS = (
    "figure",
    "figcaption",
    "picture",
    "img",
    "video",
    "audio",
    "source",
    ".vnn-content-image",
    ".image",
    ".photo",
    ".caption",
    ".image-caption",
    ".image-desc",
    ".image_desc",
    ".video-embed",
    ".gallery",
    ".slideshow",
    "[data-vnnembedtype='image']",
    "[data-vnnembedtype='video']",
    "[data-vnnembedtype='audio']",
    "[data-vnnembedtype='gallery']",
    "table.FmsArticleBoxStyle.ImageBox",
)

TEXT_NODE_SELECTOR = "h2, h3, h4, p, li, blockquote, th, td, .vnn-question"
ARTICLE_ID_RE = re.compile(r"-(\d{5,})\.html$", re.IGNORECASE)
INVALID_WINDOWS_CHARS_RE = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}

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
    "H.",
    "Q.",
    "P.",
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
    r"(?:ông|bà|anh|chị|cô|chú|họ|người này|"
    r"thủ tướng|tổng bí thư|bộ trưởng|đại diện|"
    rf"[{VIETNAMESE_UPPERCASE}][^\W\d_'-]*)\s+"
    r"(?:nói|hỏi|đáp|cho biết|kể|khẳng định|nhận định|"
    r"giải thích|thừa nhận|viết|tiếp lời)\b",
    re.IGNORECASE | re.UNICODE,
)
QUOTE_CONTINUATION_RE = re.compile(
    r"(?:rồi|và|nhưng|còn|mà|thì|sau đó|ông|bà|anh|chị|cô|họ|người này)\b",
    re.IGNORECASE | re.UNICODE,
)
MEDIA_CREDIT_AT_START_RE = re.compile(
    r"^(?:xem\s+)?(?:ảnh|photo|video|clip|nguồn)\s*:", re.IGNORECASE
)
MEDIA_CREDIT_ANYWHERE_RE = re.compile(
    r"(?:ảnh|photo|video|clip|nguồn)\s*:", re.IGNORECASE
)
TRAILING_SOURCE_PREFIX_RE = re.compile(
    r"^Theo\s+([^;:!?]{1,80}?)\.?$", re.IGNORECASE
)
TRAILING_CREDIT_RE = re.compile(
    r"^(?:Bài(?:\s+và\s+ảnh)?|Tác giả|Ảnh|Nguồn)\s*:\s*\S.{0,100}$",
    re.IGNORECASE,
)
NAME_TOKEN_RE = re.compile(
    r"^[^\W\d_]+(?:[.'’][^\W\d_]+)*\.?$", re.UNICODE
)
KNOWN_SOURCE_NAMES = {
    "afp",
    "ap",
    "bbc",
    "cnn",
    "reuters",
    "tân hoa xã",
    "thông tấn xã việt nam",
    "vietnamnet",
    "vnexpress",
    "xinhua",
    "zvezda",
}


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


@dataclass
class ArticleJob:
    article_id: str
    url: str
    targets: set[Path] = field(default_factory=set)


@dataclass(frozen=True)
class ArticleResult:
    url: str
    saved_files: int = 0
    skipped_files: int = 0
    error: str = ""


class RateLimiter:
    """Giãn thời điểm bắt đầu request giữa tất cả worker."""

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
            now = time.monotonic()
            wait_seconds = self._next_request - now
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            self._next_request = time.monotonic() + self.delay

    def penalize(self, seconds: float) -> None:
        """Tạm dừng mọi worker sau phản hồi 429 mà không giảm tốc bình thường."""
        seconds = max(0.0, seconds)
        if seconds == 0:
            return
        with self._lock:
            if self.shared_file is not None:
                self._penalize_shared(seconds)
            else:
                self._next_request = max(
                    self._next_request, time.monotonic() + seconds
                )

    def _wait_shared(self) -> None:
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
                raw_value = handle.read(80).decode("ascii", errors="ignore").strip()
                try:
                    next_request = float(raw_value) if raw_value else 0.0
                except ValueError:
                    next_request = 0.0

                now = time.monotonic()
                # Bỏ timestamp vô lý còn lại sau khi máy khởi động lại.
                if next_request - now > max(3600.0, self.delay * 4):
                    next_request = 0.0
                reserved_at = max(now, next_request)
                wait_seconds = reserved_at - now
                reservation_spacing = self.delay
                if reservation_spacing == 0 and wait_seconds > 0:
                    # Sau cooldown 429, cho các worker thức dậy lần lượt thay
                    # vì cùng bắn lại request ở đúng một thời điểm.
                    reservation_spacing = RECOVERY_REQUEST_SPACING

                handle.seek(1)
                handle.truncate()
                handle.write(
                    f"{reserved_at + reservation_spacing:.9f}".encode("ascii")
                )
                handle.flush()
            finally:
                self._release_file_lock(handle)
        if wait_seconds > 0:
            time.sleep(wait_seconds)

    def _penalize_shared(self, seconds: float) -> None:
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
                raw_value = handle.read(80).decode("ascii", errors="ignore").strip()
                try:
                    next_request = float(raw_value) if raw_value else 0.0
                except ValueError:
                    next_request = 0.0
                blocked_until = max(next_request, time.monotonic() + seconds)
                handle.seek(1)
                handle.truncate()
                handle.write(f"{blocked_until:.9f}".encode("ascii"))
                handle.flush()
            finally:
                self._release_file_lock(handle)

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
    """Tránh lỗi khi console Windows không dùng bảng mã tiếng Việt."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def build_session() -> requests.Session:
    # Retry được thực hiện trong fetch_html để mỗi lần thử lại vẫn đi qua
    # bộ giới hạn tốc độ dùng chung giữa các tiến trình.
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


def normalize_vietnamnet_url(raw_url: str, base_url: str = BASE_URL) -> str:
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
    if port not in {None, 80, 443}:
        raise CrawlError(f"URL dùng cổng không được phép: {url}")
    if host not in MAIN_HOSTS:
        raise CrawlError(f"URL chuyển ra ngoài vietnamnet.vn: {url}")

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
        except (requests.ConnectionError, requests.Timeout):
            if attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise
            time.sleep(min(2**attempt, 8) + random.uniform(0.0, 0.25))
            continue

        if (
            response.status_code in RETRY_STATUS_CODES
            and attempt + 1 < MAX_FETCH_ATTEMPTS
        ):
            status_code = response.status_code
            retry_after_text = response.headers.get("Retry-After", "").strip()
            try:
                retry_after = min(300.0, max(0.0, float(retry_after_text)))
            except ValueError:
                retry_after = float(min(2**attempt, 8))
            response.close()
            if status_code == 429:
                # Chia sẻ thời điểm được thử lại cho toàn bộ worker để tránh
                # một loạt tiến trình cùng tiếp tục dồn request khi bị chặn.
                limiter.penalize(max(1.0, retry_after))
            else:
                time.sleep(retry_after + random.uniform(0.0, 0.25))
            continue

        response.raise_for_status()
        break

    if response is None:
        raise CrawlError(f"Không nhận được phản hồi HTML: {url}")

    final_url = normalize_vietnamnet_url(response.url)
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
    match = ARTICLE_ID_RE.search(urlsplit(url).path)
    return match.group(1) if match else None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_vietnamnet_url(raw_url, base_url)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    clean_url = urlunsplit(("https", "vietnamnet.vn", parsed.path, "", ""))
    article_id = article_id_from_url(clean_url)
    if article_id is None:
        return None
    return clean_url, article_id


def article_filename(url: str, article_id: str) -> str:
    stem = Path(unquote(urlsplit(url).path)).stem
    stem = safe_name(stem, f"bai-bao-{article_id}", max_length=170)
    if article_id not in stem:
        stem = safe_name(
            f"{stem}-{article_id}", f"bai-bao-{article_id}", max_length=170
        )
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
        url = normalize_vietnamnet_url(href, base_url)
    except CrawlError:
        return None
    name = normalize_text(str(anchor.get("title") or anchor.get_text(" ", strip=True)))
    if not name:
        return None
    return Section(name=name, url=url)


def discover_navigation(soup: BeautifulSoup) -> list[MajorSection]:
    nav = soup.select_one("nav.mainNav") or soup.select_one("nav.main-nav")
    if nav is None:
        raise CrawlError("Không tìm thấy thanh điều hướng chính của VietnamNet.")
    menu = nav.select_one("ul.mainNav__list")
    if menu is None:
        raise CrawlError("Không tìm thấy danh sách mục lớn của VietnamNet.")

    majors: list[MajorSection] = []
    seen_major_urls: set[str] = set()
    for item in menu.find_all("li", recursive=False):
        classes = set(item.get("class") or [])
        if "no-action" in classes:
            continue
        anchor = item.find("a", href=True, recursive=False)
        if anchor is None:
            continue
        major = _section_from_anchor(anchor, BASE_URL)
        if major is None or major.url in seen_major_urls:
            continue

        subcategories: list[Section] = []
        seen_sub_urls: set[str] = set()
        submenu = item.find("ul", class_="sub__menu", recursive=False)
        if submenu is not None:
            for subitem in submenu.find_all("li", recursive=False):
                subanchor = subitem.find("a", href=True)
                if subanchor is None:
                    continue
                subcategory = _section_from_anchor(subanchor, major.url)
                if (
                    subcategory is not None
                    and subcategory.url != major.url
                    and subcategory.url not in seen_sub_urls
                ):
                    subcategories.append(subcategory)
                    seen_sub_urls.add(subcategory.url)

        majors.append(
            MajorSection(
                name=major.name,
                url=major.url,
                subcategories=tuple(subcategories),
            )
        )
        seen_major_urls.add(major.url)

    if not majors:
        raise CrawlError("Thanh điều hướng không có mục báo hợp lệ.")
    return majors


def extract_article_links(soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
    scope = soup.select_one("main") or soup.select_one(".main") or soup
    result: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    anchors = scope.select(
        ".verticalPost__main-title a[href], "
        ".horizontalPost__main-title a[href], "
        ".vnn-title a[href]"
    )
    for anchor in anchors:
        parsed = canonical_article_url(str(anchor.get("href", "")), page_url)
        if parsed is None:
            continue
        url, article_id = parsed
        if article_id not in seen_ids:
            result.append((url, article_id))
            seen_ids.add(article_id)
    return result


def next_listing_url(soup: BeautifulSoup, page_url: str) -> str | None:
    anchor = soup.select_one(".pagination .pagination-next a[href]")
    if anchor is None:
        active = soup.select_one(".pagination__list-item.active")
        sibling = active.find_next_sibling("li") if active is not None else None
        anchor = sibling.find("a", href=True) if sibling is not None else None
    if anchor is None:
        return None
    try:
        return normalize_vietnamnet_url(str(anchor["href"]), page_url)
    except CrawlError:
        return None


def listing_base_path(path: str) -> str:
    """Chuẩn hóa cả /muc-page1 và /muc-page1.html về cùng đường dẫn gốc."""
    return re.sub(r"-page\d+(?=\.html$|$)", "", path.rstrip("/"))


def collect_section_articles(
    session: requests.Session,
    section: Section,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
    on_articles: Callable[[list[tuple[str, str]], int, int], None] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    current_url = section.url
    seen_pages: set[str] = set()
    seen_ids: set[str] = set()
    fingerprints: set[tuple[str, ...]] = set()
    articles: list[tuple[str, str]] = []
    errors: list[str] = []
    expected_base_path: str | None = None
    progress_width = 0
    progress_active = False

    def show_progress(message: str) -> None:
        nonlocal progress_active, progress_width
        progress_active = True
        if on_progress is not None:
            on_progress(message)
            return
        progress_width = max(progress_width, len(message))
        print(f"\r    {message.ljust(progress_width)}", end="", flush=True)

    def finish_progress() -> None:
        if progress_active:
            print(flush=True)

    page_number = 0
    while max_pages == 0 or page_number < max_pages:
        page_number += 1
        if current_url in seen_pages:
            break
        seen_pages.add(current_url)
        show_progress(
            f"{section.name}: đang tải trang {page_number} | "
            f"đã tìm thấy {len(articles)} bài"
        )
        try:
            html, final_url = fetch_html(session, current_url, limiter)
        except (CrawlError, requests.RequestException) as exc:
            errors.append(f"{current_url}\t{normalize_text(str(exc))}")
            show_progress(
                f"{section.name}: lỗi khi tải trang {page_number} | "
                f"đã tìm thấy {len(articles)} bài"
            )
            break

        final_path = urlsplit(final_url).path.rstrip("/")
        if page_number == 1:
            expected_base_path = listing_base_path(final_path)
        elif expected_base_path and listing_base_path(final_path) != expected_base_path:
            break

        soup = BeautifulSoup(html, "html.parser")
        page_articles = extract_article_links(soup, final_url)
        fingerprint = tuple(article_id for _, article_id in page_articles)
        if not fingerprint or fingerprint in fingerprints:
            break
        fingerprints.add(fingerprint)

        new_page_articles: list[tuple[str, str]] = []
        limit_reached = False
        for url, article_id in page_articles:
            if article_id in seen_ids:
                continue
            articles.append((url, article_id))
            new_page_articles.append((url, article_id))
            seen_ids.add(article_id)
            if max_articles and len(articles) >= max_articles:
                limit_reached = True
                break

        if on_articles is not None and new_page_articles:
            on_articles(new_page_articles, page_number, len(articles))

        show_progress(
            f"{section.name}: đã quét trang {page_number} | "
            f"đã tìm thấy {len(articles)} bài"
        )

        if limit_reached:
            finish_progress()
            return articles, errors
        if not new_page_articles:
            break
        next_url = next_listing_url(soup, final_url)
        if next_url is None:
            break
        current_url = next_url

    finish_progress()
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
        for node in container.select(selector):
            node.decompose()


def remove_adjacent_media_captions(container: Tag) -> None:
    """Bỏ đoạn chú thích đặt ngay sau figure/video thay vì nằm trong figcaption."""
    selectors = (
        "figure",
        ".vnn-content-image",
        ".video-embed",
        "table.FmsArticleBoxStyle.ImageBox",
        "[data-vnnembedtype='image']",
        "[data-vnnembedtype='video']",
        "[data-vnnembedtype='gallery']",
    )
    for selector in selectors:
        for media in list(container.select(selector)):
            if media.parent is None:
                continue
            sibling = media.find_next_sibling()
            if not isinstance(sibling, Tag) or sibling.name not in {"p", "div"}:
                continue
            style = str(sibling.get("style", "")).replace(" ", "").lower()
            text = normalize_text(sibling.get_text(" ", strip=True))
            is_centered = (
                str(sibling.get("align", "")).lower() == "center"
                or "text-align:center" in style
            )
            if text and (
                MEDIA_CREDIT_ANYWHERE_RE.search(text)
                or (is_centered and sibling.find(("em", "i")) is not None)
            ):
                sibling.decompose()


def extract_author_names(soup: BeautifulSoup) -> set[str]:
    names: set[str] = set()
    selectors = (
        ".article-detail-author .name",
        ".article-detail-author__info .name",
        "[itemprop='author'] [itemprop='name']",
        "meta[name='author']",
    )
    for selector in selectors:
        for node in soup.select(selector):
            value = (
                node.get("content")
                if node.name == "meta"
                else node.get_text(" ", strip=True)
            )
            if value and (name := normalize_text(str(value))):
                names.add(name.casefold())
    return names


def looks_like_old_byline(value: str) -> bool:
    """Nhận diện bảo thủ dòng chỉ gồm một hoặc nhiều tên người ở cuối bài cũ."""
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


def looks_like_trailing_source(value: str) -> bool:
    """Chỉ nhận dòng ``Theo <nguồn riêng>`` thay vì xóa mọi câu mở đầu bằng Theo."""
    text = normalize_text(value)
    if text.startswith("(") and text.endswith(")"):
        text = normalize_text(text[1:-1])
    match = TRAILING_SOURCE_PREFIX_RE.fullmatch(text)
    if match is None:
        return False
    source = match.group(1).strip().rstrip(".")
    if source.casefold() in KNOWN_SOURCE_NAMES:
        return True
    tokens = source.split()
    if not 1 <= len(tokens) <= 8:
        return False
    for token in tokens:
        if token.casefold() in {"và", "&"}:
            continue
        letters = [character for character in token if character.isalpha()]
        if not letters or not letters[0].isupper():
            return False
    return True


def trim_trailing_credits(
    blocks: list[str], author_names: set[str], allow_old_byline: bool
) -> list[str]:
    """Bỏ credit/byline ở đuôi mà không xóa vô điều kiện đoạn cuối bài."""
    cleaned = list(blocks)
    while cleaned:
        tail = normalize_text(cleaned[-1])
        folded = tail.casefold()
        is_known_author = folded in author_names or (
            folded.startswith("tác giả:")
            and normalize_text(tail.partition(":")[2]).casefold() in author_names
        )
        if (
            is_known_author
            or looks_like_trailing_source(tail)
            or TRAILING_CREDIT_RE.fullmatch(tail)
            or (allow_old_byline and looks_like_old_byline(tail))
        ):
            cleaned.pop()
            continue
        break
    return cleaned


def extract_text_blocks(container: Tag, author_names: set[str]) -> list[str]:
    remove_adjacent_media_captions(container)
    remove_nodes(container, MEDIA_SELECTORS)
    remove_nodes(container, NOISE_SELECTORS)
    blocks: list[str] = []

    for node in container.select(TEXT_NODE_SELECTOR):
        # Chỉ lấy node lá để li/blockquote/td không lặp nội dung p bên trong.
        if node.select_one(TEXT_NODE_SELECTOR):
            continue
        style = str(node.get("style", "")).replace(" ", "").lower()
        if (
            str(node.get("align", "")).lower() == "right"
            or "text-align:right" in style
        ):
            continue

        text = normalize_text(node.get_text(" ", strip=True))
        if not text or MEDIA_CREDIT_AT_START_RE.match(text):
            continue
        folded = text.casefold()
        if folded in author_names or (
            folded.startswith("tác giả:")
            and normalize_text(text.partition(":")[2]).casefold() in author_names
        ):
            continue
        if not blocks or blocks[-1].casefold() != folded:
            blocks.append(text)
    return blocks


def _hide_dots(match: re.Match[str]) -> str:
    return match.group(0).replace(".", PROTECTED_DOT)


def split_vietnamese_sentences(value: str) -> list[str]:
    text = normalize_text(value)
    if not text:
        return []

    # Bảo vệ dấu chấm trong số, viết tắt và tên viết tắt.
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

        # Giữ câu dẫn kiểu “Ai?” ông hỏi. hoặc “Đồng ý!” Lan nói.
        ending = match.group(0)
        following = protected[next_position:]
        closes_quote = any(character in ending for character in '"”’»')
        if closes_quote and (
            REPORTING_CLAUSE_RE.match(following)
            or QUOTE_CONTINUATION_RE.match(following)
        ):
            continue

        sentence = protected[start : match.end()].replace(PROTECTED_DOT, ".").strip()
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
            "h1.content-detail-title",
            "article h1",
            "meta[property='og:title']",
            "title",
        ),
    )
    description = first_text(
        soup,
        (
            ".content-detail-sapo",
            "meta[property='og:description']",
            "meta[name='description']",
        ),
    )
    author_names = extract_author_names(soup)

    container = None
    for selector in ARTICLE_CONTAINER_SELECTORS:
        candidates = soup.select(selector)
        if candidates:
            container = max(
                candidates, key=lambda node: len(node.get_text(" ", strip=True))
            )
            break
    blocks = extract_text_blocks(container, author_names) if container is not None else []
    blocks = trim_trailing_credits(
        blocks,
        author_names,
        allow_old_byline=soup.select_one(
            ".article-detail-author, .article-detail-author__info"
        )
        is None,
    )

    ordered_blocks = list(blocks)
    if description and not any(
        description.casefold() == item.casefold() for item in ordered_blocks
    ):
        ordered_blocks.insert(0, description)
    if title and not any(title.casefold() == item.casefold() for item in ordered_blocks):
        ordered_blocks.insert(0, title)
    if not ordered_blocks:
        raise CrawlError("Trang không có vùng nội dung bài VietnamNet hợp lệ.")

    lines: list[str] = []
    for block in ordered_blocks:
        for sentence in split_vietnamese_sentences(block):
            if sentence and (not lines or lines[-1].casefold() != sentence.casefold()):
                lines.append(sentence)
    if not lines:
        raise CrawlError(
            "Không tìm thấy văn bản bài báo sau khi bỏ nội dung ảnh/video."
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
    job: ArticleJob,
    overwrite: bool,
    limiter: RateLimiter,
) -> ArticleResult:
    targets = sorted(job.targets, key=str)
    targets_to_write = (
        targets
        if overwrite
        else [path for path in targets if not existing_text_is_conforming(path)]
    )
    skipped_files = len(targets) - len(targets_to_write)
    if not targets_to_write:
        return ArticleResult(url=job.url, skipped_files=skipped_files)

    try:
        html, final_url = fetch_html(worker_session(), job.url, limiter)
        if article_id_from_url(final_url) != job.article_id:
            raise CrawlError(f"Bài đã chuyển sang URL không hợp lệ: {final_url}")
        lines = extract_article_lines(html)
        content = "\n".join(line for line in lines if line.strip()) + "\n"
        if "\n\n" in content:
            raise CrawlError("Bộ tách câu tạo ra dòng trắng ngoài ý muốn.")

        saved_files = 0
        write_errors: list[str] = []
        for path in targets_to_write:
            try:
                write_text_atomic(path, content)
                saved_files += 1
            except OSError as exc:
                write_errors.append(f"{path}: {normalize_text(str(exc))}")
        return ArticleResult(
            url=job.url,
            saved_files=saved_files,
            skipped_files=skipped_files,
            error=" | ".join(write_errors),
        )
    except (CrawlError, OSError, requests.RequestException) as exc:
        return ArticleResult(
            url=job.url,
            skipped_files=skipped_files,
            error=normalize_text(str(exc)),
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự đọc các mục lớn VietnamNet, tải mục Tất cả và toàn bộ mục con "
            "song song; mỗi câu nằm trên một dòng TXT, không kèm chú thích ảnh "
            "hoặc tên tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Thư mục dữ liệu gốc (mặc định: DataRaw\\Báo VietnamNet)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang tối đa mỗi mục cần tải; 0 = đi đến cuối phân trang (mặc định: 0)",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=0,
        help="Số bài tối đa mỗi mục cần tải; 0 = không giới hạn trong số trang đã chọn",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Số bài tải song song, từ 1 đến 16 (mặc định: 2)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Khoảng cách tối thiểu giữa hai request, tính bằng giây (mặc định: 1.0)",
    )
    parser.add_argument(
        "--shared-rate-file",
        type=Path,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--major",
        action="append",
        help="Chỉ tải mục lớn khớp tên này; có thể dùng nhiều lần, không cần gõ dấu",
    )
    parser.add_argument(
        "--major-exact",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--assigned-major-name",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--assigned-major-url",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--assigned-subcategory-name",
        action="append",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--assigned-subcategory-url",
        action="append",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--subcategory",
        action="append",
        help="Chỉ tải mục con khớp tên này; có thể dùng nhiều lần, không cần gõ dấu",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Ghi đè tệp TXT; mặc định bỏ qua tệp đã đúng định dạng",
    )
    parser.add_argument(
        "--error-log",
        type=Path,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--status-file",
        type=Path,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--list-sections",
        action="store_true",
        help="Chỉ in cây chuyên mục VietnamNet rồi thoát, không tải bài",
    )
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> int:
    if args.pages < 0:
        raise CrawlError("--pages không được âm; dùng 0 để đi đến cuối phân trang.")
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
            "--assigned-major-name và --assigned-major-url phải được dùng cùng nhau."
        )
    if has_assigned_name and args.major:
        raise CrawlError("Không dùng --major cùng với mục đã được gán cho worker.")
    assigned_subcategory_names = args.assigned_subcategory_name or []
    assigned_subcategory_urls = args.assigned_subcategory_url or []
    if len(assigned_subcategory_names) != len(assigned_subcategory_urls):
        raise CrawlError(
            "Số --assigned-subcategory-name và --assigned-subcategory-url "
            "phải bằng nhau."
        )
    if assigned_subcategory_names and not has_assigned_name:
        raise CrawlError("Mục con được gán chỉ dùng cùng mục lớn được gán cho worker.")
    return args.pages


def selected_majors(
    homepage_html: bytes,
    major_filters: list[str] | None,
    exact: bool = False,
) -> list[MajorSection]:
    exact_names = (
        {fold_for_match(name) for name in major_filters}
        if exact and major_filters
        else set()
    )
    return [
        major
        for major in discover_navigation(BeautifulSoup(homepage_html, "html.parser"))
        if (
            fold_for_match(major.name) in exact_names
            if exact_names
            else matches_filters(major.name, major_filters)
        )
    ]


def sections_for_major(
    major: MajorSection, subcategory_filters: list[str] | None
) -> list[Section]:
    # Mỗi mục lớn luôn tải trang tổng hợp "Tất cả" trước, sau đó mới tải
    # từng mục con. Một bài có thể xuất hiện ở cả hai nơi và được lưu đúng
    # vào cả hai thư mục theo yêu cầu.
    candidates = [
        Section(name="Tất cả", url=major.url),
        *major.subcategories,
    ]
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
    max_pages = validate_args(args)
    if args.error_log is not None:
        try:
            args.error_log.resolve().unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa log lỗi cũ: {normalize_text(str(exc))}",
                file=sys.stderr,
            )

    status_file = args.status_file.resolve() if args.status_file is not None else None
    status_warning_emitted = False
    last_status_write = 0.0
    if status_file is not None:
        try:
            status_file.unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa trạng thái cũ: {normalize_text(str(exc))}",
                file=sys.stderr,
            )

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
        assigned_names = args.assigned_subcategory_name or []
        assigned_urls = args.assigned_subcategory_url or []
        assigned_subcategories = tuple(
            Section(
                name=normalize_text(name),
                url=normalize_vietnamnet_url(url),
            )
            for name, url in zip(assigned_names, assigned_urls, strict=True)
        )
        majors = [
            MajorSection(
                name=normalize_text(args.assigned_major_name),
                url=normalize_vietnamnet_url(args.assigned_major_url),
                subcategories=assigned_subcategories,
            )
        ]
        print(
            f"Đang xử lý mục được giao: {majors[0].name} "
            f"({len(sections_for_major(majors[0], args.subcategory))} mục cần tải)"
        )
    else:
        print("Đang đọc thanh điều hướng VietnamNet...")
        homepage_html, _ = fetch_html(main_session, BASE_URL, limiter)
        majors = selected_majors(homepage_html, args.major, exact=args.major_exact)
    if not majors:
        raise CrawlError("Không có mục lớn nào khớp bộ lọc --major.")
    matching_section_count = sum(
        len(sections_for_major(major, args.subcategory)) for major in majors
    )
    if matching_section_count == 0:
        raise CrawlError("Không có mục nào khớp bộ lọc --subcategory.")
    publish_status(f"Đã tìm thấy {matching_section_count} mục cần tải", force=True)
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
    scheduled_articles: set[tuple[str, Path]] = set()
    max_pending = max(args.workers * 4, 4)
    live_width = 0

    def update_live_line(message: str) -> None:
        nonlocal live_width
        publish_status(message)
        live_width = max(live_width, len(message))
        print(f"\r    {message.ljust(live_width)}", end="", flush=True)

    def download_status() -> str:
        return (
            f"xử lý {completed_articles}/{submitted_articles} | "
            f"lưu {saved_files} | bỏ qua {skipped_files} | "
            f"đang tải/chờ {len(pending)} | lỗi bài {failed_articles}"
        )

    def record_completed(future: Future[ArticleResult]) -> None:
        nonlocal completed_articles, failed_articles, saved_files, skipped_files
        job = pending.pop(future)
        completed_articles += 1
        try:
            result = future.result()
        except Exception as exc:  # Bảo vệ vòng crawl trước lỗi worker ngoài dự kiến.
            failed_articles += 1
            message = normalize_text(str(exc)) or exc.__class__.__name__
            errors.append(f"{job.url}\t{message}")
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
            print(
                f"\n[{major.name}] Có {len(sections)} mục cần quét.",
                flush=True,
            )
            for section_index, section in enumerate(sections, start=1):
                folder = major_folder / safe_name(section.name, "Mục khác")
                folder.mkdir(parents=True, exist_ok=True)
                publish_status(
                    f"{section.name}: bắt đầu mục {section_index}/{len(sections)} | "
                    f"{download_status()}",
                    force=True,
                )
                print(
                    f"\n[{major.name} > {section.name}] Quét và tải bài song song...",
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
                        target_key = (article_id, target_folder)
                        if target_key in scheduled_articles:
                            continue

                        while len(pending) >= max_pending:
                            harvest_completed(block=True)
                            update_live_line(
                                f"{section_name}: trang {page_number} | "
                                f"đã tìm thấy {total_found} bài | {download_status()}"
                            )

                        job = ArticleJob(article_id=article_id, url=url)
                        job.targets.add(target)
                        future = executor.submit(
                            download_article_job, job, args.overwrite, limiter
                        )
                        pending[future] = job
                        scheduled_articles.add(target_key)
                        submitted_articles += 1

                articles, listing_errors = collect_section_articles(
                    main_session,
                    section,
                    max_pages=max_pages,
                    max_articles=args.max_articles,
                    limiter=limiter,
                    on_articles=enqueue_articles,
                    on_progress=report_listing_progress,
                )
                errors.extend(listing_errors)
                listing_error_count += len(listing_errors)
                harvest_completed(block=False)
                section_summary = (
                    f"{section.name}: quét xong {len(articles)} bài "
                    f"({section_index}/{len(sections)}) | {download_status()}"
                )
                publish_status(section_summary, force=True)
                print(f"  {section_summary}", flush=True)

        if pending:
            print("\nĐã quét xong. Đang hoàn tất các bài còn trong hàng tải...")
        while pending:
            harvest_completed(block=True)
            update_live_line(f"Hoàn tất hàng tải | {download_status()}")
        if submitted_articles:
            print(flush=True)

    if not submitted_articles:
        raise CrawlError("Không tìm thấy bài báo nào trong các mục lớn đã chọn.")

    if errors:
        error_log = (
            args.error_log.resolve()
            if args.error_log is not None
            else output_root / "_crawl_errors.txt"
        )
        write_text_atomic(
            error_log, "\n".join(normalize_text(item) for item in errors) + "\n"
        )
        print(f"Chi tiết lỗi: {error_log}")
    elif args.error_log is not None:
        try:
            args.error_log.resolve().unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"Cảnh báo: không thể xóa log lỗi cũ: {normalize_text(str(exc))}",
                file=sys.stderr,
            )
    final_summary = (
        f"Hoàn tất {submitted_articles} bài. Đã lưu {saved_files} tệp, "
        f"bỏ qua {skipped_files} tệp có sẵn, lỗi {failed_articles} bài, "
        f"lỗi quét {listing_error_count} trang."
    )
    publish_status(final_summary, force=True)
    print(final_summary)
    return 0


def cleanup_python_cache() -> None:
    """Xóa bytecode trong DataRaw sau khi chương trình kết thúc."""
    if os.environ.get("VIETNAMNET_SKIP_CACHE_CLEANUP") == "1":
        return
    cache_dir = Path(__file__).resolve().parent / "__pycache__"
    if not cache_dir.is_dir():
        return
    try:
        for item in cache_dir.iterdir():
            if item.is_file() or item.is_symlink():
                item.unlink()
        cache_dir.rmdir()
    except OSError as exc:
        print(
            f"Cảnh báo: không thể xóa hết cache Python: {normalize_text(str(exc))}",
            file=sys.stderr,
        )


def main() -> int:
    configure_console_encoding()
    try:
        args = parse_args()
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
