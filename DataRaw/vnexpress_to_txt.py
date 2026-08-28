"""Thu thập bài báo VnExpress theo cây mục lớn/mục nhỏ và lưu thành TXT."""

from __future__ import annotations

import argparse
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://vnexpress.net/"
MAIN_HOSTS = {"vnexpress.net", "www.vnexpress.net"}
MAX_CATEGORY_PAGES = 20
MAX_HTML_SIZE = 20 * 1024 * 1024
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "vnexpress"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 VnExpressTextCollector/1.0"
)

ARTICLE_CONTAINER_SELECTORS = (
    "article.fck_detail",
    ".fck_detail",
    "[itemprop='articleBody']",
    "article.article-detail",
    ".article-body",
    ".content-detail",
    ".content_detail",
)

NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "iframe",
    "form",
    "button",
    ".banner-ads",
    ".box_quangcao",
    ".box-tinlienquan",
    ".box-tin-lien-quan",
    ".related_news",
    ".box-related-news",
    ".social_share",
    ".social_pin",
    ".box_comment",
    ".component",
    "[data-component]",
    ".btn_guicauhoi_detail",
    "ul.list-news",
    "[id^='google_ads']",
    "[rel~='author']",
    "[itemprop='author']",
    "[class*='author']",
)

# Xóa toàn bộ node chứa ảnh/video trước khi lấy chữ. Vì vậy chương trình không
# lấy chú thích ảnh, credit ảnh, thuộc tính alt hay chữ nằm trong slideshow.
MEDIA_SELECTORS = (
    "figure",
    "figcaption",
    "table.tplCaption",
    ".item_slide_show",
    ".wrap_pic",
    ".box_embed_video",
    ".box_embed_video_parent",
    ".embed_video_new",
    ".video-container",
    ".embed-container",
    "p.Image",
    "td.Image",
    ".desc_cation",
    ".des_caption",
    ".inner_caption",
)

TEXT_TAGS = ("h2", "h3", "h4", "p", "li", "blockquote", "th", "td")
ARTICLE_ID_RE = re.compile(r"-(\d{5,})(?:-[a-z0-9-]+)?\.html$", re.IGNORECASE)
DENIED_ARTICLE_PREFIXES = {
    "tac-gia",
    "tag",
    "topic",
    "danh-sach-topic",
    "video",
    "podcast",
    "vne-go",
}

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
    "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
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
TRAILING_MEDIA_CREDIT_RE = re.compile(
    r"\s*(?:\(|[-–—])?\s*(?:ảnh|photo|video)\s*:\s*[^\n)]*(?:\))?\s*$",
    re.IGNORECASE,
)
MEDIA_CREDIT_AT_START_RE = re.compile(r"^(?:ảnh|photo|video)\s*:", re.IGNORECASE)


class CrawlError(RuntimeError):
    """Lỗi có thể hiển thị trực tiếp cho người dùng mà không cần traceback."""


@dataclass(frozen=True)
class Section:
    name: str
    url: str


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

    def __init__(self, delay: float) -> None:
        self.delay = max(0.0, delay)
        self._lock = threading.Lock()
        self._next_request = 0.0

    def wait(self) -> None:
        if self.delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait_seconds = self._next_request - now
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            self._next_request = time.monotonic() + self.delay


_thread_local = threading.local()


def configure_console_encoding() -> None:
    """Tránh lỗi khi console Windows đang dùng bảng mã không hỗ trợ tiếng Việt."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def build_session() -> requests.Session:
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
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


def normalize_vnexpress_url(raw_url: str, base_url: str = BASE_URL) -> str:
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
        raise CrawlError(f"URL chuyển ra ngoài vnexpress.net: {url}")

    return urlunsplit(
        (parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def fetch_html(
    session: requests.Session, url: str, limiter: RateLimiter
) -> tuple[bytes, str]:
    limiter.wait()
    response = session.get(url, timeout=(10, 40), allow_redirects=True)
    response.raise_for_status()

    final_url = normalize_vnexpress_url(response.url)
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
    first_path_part = parsed.path.strip("/").split("/", 1)[0].lower()
    if first_path_part in DENIED_ARTICLE_PREFIXES:
        return None
    match = ARTICLE_ID_RE.search(parsed.path)
    return match.group(1) if match else None


def canonical_article_url(raw_url: str, base_url: str) -> tuple[str, str] | None:
    try:
        url = normalize_vnexpress_url(raw_url, base_url)
    except CrawlError:
        return None
    parsed = urlsplit(url)
    clean_url = urlunsplit(("https", "vnexpress.net", parsed.path, "", ""))
    article_id = article_id_from_url(clean_url)
    if article_id is None:
        return None
    return clean_url, article_id


def article_filename(url: str, article_id: str) -> str:
    stem = Path(unquote(urlsplit(url).path)).stem
    stem = safe_name(stem, f"bai-bao-{article_id}", max_length=150)
    if article_id not in stem:
        stem = safe_name(
            f"{stem}-{article_id}", f"bai-bao-{article_id}", max_length=150
        )
    return stem + ".txt"


def fold_for_match(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value.casefold()).replace("đ", "d")
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn")


def matches_filters(name: str, filters: list[str] | None) -> bool:
    if not filters:
        return True
    folded_name = fold_for_match(name)
    return any(fold_for_match(item) in folded_name for item in filters)


def discover_major_sections(soup: BeautifulSoup) -> list[Section]:
    nav = soup.select_one("#wrap-main-nav nav.main-nav") or soup.select_one(
        "nav.main-nav"
    )
    if nav is None:
        raise CrawlError("Không tìm thấy thanh điều hướng chính của VnExpress.")

    parent = nav.find("ul", class_="parent")
    if parent is None:
        raise CrawlError("Không tìm thấy danh sách mục lớn của VnExpress.")

    sections: list[Section] = []
    seen_urls: set[str] = set()
    for item in parent.find_all("li", recursive=False):
        if not item.has_attr("data-id") or "vnego" in (item.get("class") or []):
            continue
        anchor = item.find("a", href=True, recursive=False)
        if anchor is None:
            continue
        try:
            url = normalize_vnexpress_url(anchor["href"])
        except CrawlError:
            continue
        name = normalize_text(anchor.get("title") or anchor.get_text(" ", strip=True))
        if name and url not in seen_urls:
            sections.append(Section(name=name, url=url))
            seen_urls.add(url)

    if not sections:
        raise CrawlError("Thanh điều hướng không có mục báo hợp lệ.")
    return sections


def discover_subcategories(soup: BeautifulSoup, major: Section) -> list[Section]:
    nav = soup.select_one("nav.nav-folder")
    menu = nav.select_one("ul.ul-nav-folder") if nav is not None else None
    sections: list[Section] = []
    seen_urls: set[str] = set()

    if menu is not None:
        for item in menu.find_all("li", recursive=False):
            anchor = item.find("a", href=True)
            if anchor is None:
                continue
            try:
                url = normalize_vnexpress_url(anchor["href"], major.url)
            except CrawlError:
                # Bỏ các mục trỏ sang video.vnexpress.net/esportsfan.net.
                continue
            name = normalize_text(
                anchor.get("title") or anchor.get_text(" ", strip=True)
            )
            if name and url not in seen_urls:
                sections.append(Section(name=name, url=url))
                seen_urls.add(url)

    # Trang gốc của mục lớn có thể chứa bài không thuộc bất kỳ mục con nào.
    # Bucket Tất cả giúp không bỏ sót nhóm bài chỉ có breadcrumb mục cha.
    return [Section(name="Tất cả", url=major.url), *sections]


def extract_article_links(soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
    # Hợp nhất các template: trang chuẩn dùng .title-news, landing tùy biến
    # dùng .s-tit, còn giao diện Xe dùng h3.title.
    anchors = soup.select(
        ".title-news a[href], .s-tit a[href], "
        "h1 a[href], h2 a[href], h3 a[href], h4 a[href]"
    )

    result: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    for anchor in anchors:
        parsed = canonical_article_url(anchor.get("href", ""), page_url)
        if parsed is None:
            continue
        url, article_id = parsed
        if article_id not in seen_ids:
            result.append((url, article_id))
            seen_ids.add(article_id)
    return result


def next_listing_url(soup: BeautifulSoup, page_url: str) -> str | None:
    anchor = soup.select_one(".pagination a.btn-page.next-page[href]")
    if anchor is None or anchor["href"].lower().startswith("javascript:"):
        return None
    try:
        return normalize_vnexpress_url(anchor["href"], page_url)
    except CrawlError:
        return None


def collect_subcategory_articles(
    session: requests.Session,
    section: Section,
    max_pages: int,
    max_articles: int,
    limiter: RateLimiter,
) -> tuple[list[tuple[str, str]], list[str]]:
    current_url = section.url
    seen_pages: set[str] = set()
    seen_ids: set[str] = set()
    fingerprints: set[tuple[str, ...]] = set()
    articles: list[tuple[str, str]] = []
    errors: list[str] = []
    expected_base_path: str | None = None

    for page_number in range(1, max_pages + 1):
        if current_url in seen_pages:
            break
        seen_pages.add(current_url)

        try:
            html, final_url = fetch_html(session, current_url, limiter)
        except (CrawlError, requests.RequestException) as exc:
            errors.append(f"{current_url}\t{normalize_text(str(exc))}")
            break

        final_path = urlsplit(final_url).path.rstrip("/")
        if page_number == 1:
            expected_base_path = re.sub(r"-p\d+$", "", final_path)
        elif expected_base_path and not re.fullmatch(
            re.escape(expected_base_path) + r"-p\d+", final_path
        ):
            break

        soup = BeautifulSoup(html, "html.parser")
        page_articles = extract_article_links(soup, final_url)
        fingerprint = tuple(article_id for _, article_id in page_articles)
        if not fingerprint or fingerprint in fingerprints:
            break
        fingerprints.add(fingerprint)

        new_articles = 0
        for url, article_id in page_articles:
            if article_id in seen_ids:
                continue
            articles.append((url, article_id))
            seen_ids.add(article_id)
            new_articles += 1
            if max_articles and len(articles) >= max_articles:
                return articles, errors

        if new_articles == 0:
            break
        next_url = next_listing_url(soup, final_url)
        if next_url is None:
            break
        current_url = next_url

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


def longest_description(soup: BeautifulSoup) -> str:
    descriptions = [
        normalize_text(node.get_text(" ", strip=True))
        for node in soup.select(".fck_detail p.description, article > p.description")
    ]
    descriptions = [text for text in descriptions if text]
    if descriptions:
        return max(descriptions, key=len)
    return first_text(
        soup, ("meta[property='og:description']", "meta[name='description']")
    )


def remove_nodes(container: Tag, selectors: Iterable[str]) -> None:
    for selector in selectors:
        for node in container.select(selector):
            node.decompose()


def extract_text_blocks(container: Tag) -> list[str]:
    remove_nodes(container, MEDIA_SELECTORS)
    remove_nodes(container, NOISE_SELECTORS)
    blocks: list[str] = []

    for node in container.find_all(TEXT_TAGS):
        # Chỉ lấy node lá để td/blockquote không lặp lại nội dung p bên trong.
        if node.find(TEXT_TAGS):
            continue
        text = normalize_text(node.get_text(" ", strip=True))
        if MEDIA_CREDIT_AT_START_RE.match(text):
            continue

        # VnExpress đặt byline cuối bài trong p căn phải. Bỏ toàn bộ node này
        # để không lưu tên tác giả vào TXT.
        style = str(node.get("style", "")).replace(" ", "").lower()
        is_right_aligned = (
            str(node.get("align", "")).lower() == "right"
            or "text-align:right" in style
        )
        if is_right_aligned:
            continue

        # Credit media đôi khi ngăn bằng <br> trong một đoạn không căn phải.
        if node.find("br") is not None:
            text = normalize_text(TRAILING_MEDIA_CREDIT_RE.sub("", text))
        if text and (not blocks or blocks[-1].casefold() != text.casefold()):
            blocks.append(text)
    return blocks


def _hide_dots(match: re.Match[str]) -> str:
    return match.group(0).replace(".", PROTECTED_DOT)


def split_vietnamese_sentences(value: str) -> list[str]:
    text = normalize_text(value)
    if not text:
        return []

    # Bảo vệ dấu chấm trong số (9.5, 1.000), viết tắt và tên viết tắt.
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
        closes_quote = any(char in ending for char in '"”’»')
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
        ("h1.title-detail", "article h1", "meta[property='og:title']", "title"),
    )
    description = longest_description(soup)

    container = None
    for selector in ARTICLE_CONTAINER_SELECTORS:
        candidates = soup.select(selector)
        if candidates:
            container = max(
                candidates, key=lambda node: len(node.get_text(" ", strip=True))
            )
            break

    if container is None:
        raise CrawlError("Trang không có vùng thân bài VnExpress hợp lệ.")

    blocks = extract_text_blocks(container)
    if not blocks:
        raise CrawlError("Thân bài không còn văn bản sau khi bỏ nội dung ảnh/video.")

    ordered_blocks = list(blocks)
    if description and not any(
        description.casefold() == item.casefold() for item in ordered_blocks
    ):
        ordered_blocks.insert(0, description)
    if title and not any(
        title.casefold() == item.casefold() for item in ordered_blocks
    ):
        ordered_blocks.insert(0, title)

    lines: list[str] = []
    for block in ordered_blocks:
        for sentence in split_vietnamese_sentences(block):
            if sentence and (not lines or lines[-1].casefold() != sentence.casefold()):
                lines.append(sentence)

    if not lines:
        raise CrawlError(
            "Không tìm thấy văn bản bài báo sau khi đã bỏ nội dung ảnh/video."
        )
    return lines


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(text)
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def existing_text_is_conforming(path: Path) -> bool:
    """Nhận lại file mới; tự tải lại file kiểu cũ có các dòng trắng."""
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
            "Tự đọc menu VnExpress, tạo thư mục mục lớn/mục nhỏ và lưu mỗi câu bài báo "
            "trên một dòng TXT, không kèm chú thích ảnh hoặc tên tác giả."
        )
    )
    parser.add_argument(
        "-o",
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help=(
            "Thư mục gốc để tạo cây chuyên mục "
            "(mặc định: DataRaw\\vnexpress)"
        ),
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=0,
        help="Số trang listing tối đa mỗi mục nhỏ; 0 = tối đa 20 trang (mặc định: 0)",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=0,
        help="Số bài tối đa mỗi mục nhỏ; 0 = không giới hạn trong số trang đã chọn",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Số bài tải song song, từ 1 đến 4 (mặc định: 2)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Khoảng cách tối thiểu giữa hai request, tính bằng giây (mặc định: 1.0)",
    )
    parser.add_argument(
        "--major",
        action="append",
        help="Chỉ tải mục lớn khớp tên này; có thể dùng nhiều lần, không cần gõ dấu",
    )
    parser.add_argument(
        "--subcategory",
        action="append",
        help="Chỉ tải mục nhỏ khớp tên này; có thể dùng nhiều lần, không cần gõ dấu",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Luôn ghi đè tệp TXT; mặc định chỉ bỏ qua tệp đã đúng định dạng mới "
            "và tự tải lại tệp kiểu cũ có dòng trắng"
        ),
    )
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> int:
    if args.pages == 0:
        pages = MAX_CATEGORY_PAGES
    elif 1 <= args.pages <= MAX_CATEGORY_PAGES:
        pages = args.pages
    else:
        raise CrawlError(f"--pages phải từ 1 đến {MAX_CATEGORY_PAGES}, hoặc bằng 0.")
    if args.max_articles < 0:
        raise CrawlError("--max-articles không được âm.")
    if not 1 <= args.workers <= 4:
        raise CrawlError("--workers phải từ 1 đến 4.")
    if args.delay < 0:
        raise CrawlError("--delay không được âm.")
    return pages


def crawl(args: argparse.Namespace) -> int:
    max_pages = validate_args(args)
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    limiter = RateLimiter(args.delay)
    main_session = build_session()
    errors: list[str] = []

    print("Đang đọc thanh điều hướng VnExpress...")
    homepage_html, _ = fetch_html(main_session, BASE_URL, limiter)
    majors = [
        section
        for section in discover_major_sections(
            BeautifulSoup(homepage_html, "html.parser")
        )
        if matches_filters(section.name, args.major)
    ]
    if not majors:
        raise CrawlError("Không có mục lớn nào khớp bộ lọc --major.")

    jobs: dict[str, ArticleJob] = {}
    leaf_count = 0
    for major in majors:
        major_folder = output_root / safe_name(major.name, "Mục khác")
        major_folder.mkdir(parents=True, exist_ok=True)
        print(f"\n[{major.name}] Đang đọc các mục nhỏ...")

        try:
            major_html, _ = fetch_html(main_session, major.url, limiter)
            subcategories = discover_subcategories(
                BeautifulSoup(major_html, "html.parser"), major
            )
        except (CrawlError, requests.RequestException) as exc:
            errors.append(f"{major.url}\t{normalize_text(str(exc))}")
            print(f"  Không đọc được mục lớn: {normalize_text(str(exc))}")
            continue

        subcategories = [
            section
            for section in subcategories
            if matches_filters(section.name, args.subcategory)
        ]
        if not subcategories:
            print("  Không có mục nhỏ nào khớp bộ lọc --subcategory.")
            continue

        for subcategory in subcategories:
            leaf_count += 1
            folder = major_folder / safe_name(subcategory.name, "Tất cả")
            folder.mkdir(parents=True, exist_ok=True)
            articles, listing_errors = collect_subcategory_articles(
                main_session,
                subcategory,
                max_pages=max_pages,
                max_articles=args.max_articles,
                limiter=limiter,
            )
            errors.extend(listing_errors)
            print(f"  {subcategory.name}: tìm thấy {len(articles)} bài")

            for url, article_id in articles:
                job = jobs.get(article_id)
                if job is None:
                    job = ArticleJob(article_id=article_id, url=url)
                    jobs[article_id] = job
                job.targets.add(folder / article_filename(job.url, article_id))

    if not jobs:
        raise CrawlError("Không tìm thấy bài báo nào trong các mục đã chọn.")

    target_count = sum(len(job.targets) for job in jobs.values())
    print(
        f"\nĐã quét {leaf_count} mục nhỏ: {len(jobs)} bài duy nhất, "
        f"{target_count} tệp theo cây chuyên mục."
    )
    print("Bắt đầu tải nội dung bài báo...")

    saved_files = 0
    skipped_files = 0
    failed_articles = 0
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        future_to_job = {
            executor.submit(download_article_job, job, args.overwrite, limiter): job
            for job in jobs.values()
        }
        for completed, future in enumerate(as_completed(future_to_job), start=1):
            result = future.result()
            saved_files += result.saved_files
            skipped_files += result.skipped_files
            if result.error:
                failed_articles += 1
                errors.append(f"{result.url}\t{result.error}")
            print(
                f"\r  {completed}/{len(jobs)} bài | lưu {saved_files} | "
                f"bỏ qua {skipped_files} | lỗi {failed_articles}",
                end="",
                flush=True,
            )
    print()

    if errors:
        error_log = output_root / "_crawl_errors.txt"
        write_text_atomic(
            error_log, "\n".join(normalize_text(item) for item in errors) + "\n"
        )
        print(f"Chi tiết lỗi: {error_log}")

    print(
        f"Hoàn tất. Đã lưu {saved_files} tệp, bỏ qua {skipped_files} tệp có sẵn, "
        f"lỗi {failed_articles} bài."
    )
    return 0


def main() -> int:
    configure_console_encoding()
    args = parse_args()
    try:
        return crawl(args)
    except KeyboardInterrupt:
        print("\nĐã dừng theo yêu cầu của người dùng.", file=sys.stderr)
        return 130
    except (CrawlError, OSError, requests.RequestException) as exc:
        print(f"Lỗi: {normalize_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
