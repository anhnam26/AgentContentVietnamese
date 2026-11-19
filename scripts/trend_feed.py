"""Read the official Google Trends Trending Now RSS feed."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import math
import re
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

NS = '{https://trends.google.com/trending/rss}'


def utc_text(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Timestamp must include a timezone')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


def clean_text(value):
    return ' '.join(unicodedata.normalize('NFC', value or '').split())


def web_url(value):
    value = (value or '').strip()
    if any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
        return None
    try:
        parts = urlsplit(value)
        parts.port  # Validate malformed/out-of-range ports before exporting links.
        if (parts.scheme in ('http', 'https') and parts.hostname and
                not parts.username and not parts.password and
                not any(ord(c) < 32 for c in value)):
            return value
    except ValueError:
        pass
    return None


def traffic_value(value):
    """Conservative RSS en-style traffic parser; not absolute or additive volume."""
    match = re.fullmatch(r'(\d+(?:,\d{3})*(?:\.\d+)?)\s*([KMB]?)\+?', value.strip(), re.I)
    if not match:
        return None
    number = float(match[1].replace(',', ''))
    result = number * {'': 1, 'K': 1000, 'M': 1000000, 'B': 1000000000}[match[2].upper()]
    return int(result) if math.isfinite(result) and result <= 10**15 else None


def parse_feed(payload):
    try:
        text = payload.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('RSS must be UTF-8') from exc
    # Google RSS has no DTD. Reject declarations rather than expanding entities.
    if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise ValueError('DTD/entity declarations are not allowed')
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f'Invalid RSS XML: {exc}') from exc
    channel = root.find('channel')
    if root.tag != 'rss' or channel is None:
        raise ValueError('Expected RSS channel, not HTML or another feed format')
    items, warnings, seen = [], [], set()
    for index, node in enumerate(channel.findall('item'), 1):
        title = clean_text(node.findtext('title'))
        if not title:
            warnings.append(f'item {index}: missing title; skipped')
            continue
        key = title.casefold()
        if key in seen:
            warnings.append(f'item {index}: duplicate normalized query; skipped')
            continue
        seen.add(key)
        raw_date = clean_text(node.findtext('pubDate'))
        published = None
        if raw_date:
            try:
                published = utc_text(parsedate_to_datetime(raw_date))
            except (TypeError, ValueError, OverflowError):
                warnings.append(f'item {index}: invalid or timezone-less pubDate')
        traffic = clean_text(node.findtext(NS + 'approx_traffic'))
        news, urls = [], set()
        for news_node in node.findall(NS + 'news_item'):
            url = web_url(news_node.findtext(NS + 'news_item_url'))
            if not url:
                warnings.append(f'item {index}: invalid news URL; skipped')
                continue
            if url in urls:
                continue
            urls.add(url)
            news.append({
                'title': clean_text(news_node.findtext(NS + 'news_item_title')),
                'url': url,
                'source': clean_text(news_node.findtext(NS + 'news_item_source')),
                'snippet': clean_text(news_node.findtext(NS + 'news_item_snippet')),
                'published_at': None,  # RSS item pubDate is NOT the article date.
            })
        items.append({
            'query': title, 'normalized_query': key,
            'approx_traffic_raw': traffic,
            'approx_traffic_value': traffic_value(traffic),
            'traffic_is_estimate': True,
            'feed_published_at': published, 'feed_pubdate_raw': raw_date,
            'link': web_url(node.findtext('link')),
            'description': clean_text(node.findtext('description')),
            'news': news,
        })
    nodes = channel.findall('item')
    if nodes and not items:
        raise ValueError('RSS has items but none has a valid title')
    return items, warnings


class FetchError(RuntimeError):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


def retry_delay(header, now):
    if not header:
        return None
    try:
        if header.strip().isdigit():
            return int(header)
        date = parsedate_to_datetime(header)
        if date.tzinfo is None:
            return None
        return max(0, (date.astimezone(timezone.utc) - now).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def fetch_feed(url, config):
    for attempt in range(1, config['attempts'] + 1):
        wait = config['retry_base_seconds'] * 2**(attempt - 1)
        try:
            request = Request(url, headers={'User-Agent': 'AgentContentVietnamese-Trends/1.0',
                                           'Accept': 'application/rss+xml, application/xml'})
            with urlopen(request, timeout=config['timeout_seconds']) as response:
                payload = response.read(config['max_response_bytes'] + 1)
                if len(payload) > config['max_response_bytes']:
                    raise FetchError('RSS response exceeds configured byte limit', attempt)
                return payload, attempt
        except HTTPError as exc:
            code = exc.code
            header = exc.headers.get('Retry-After') if exc.headers else None
            exc.close()
            if code not in (408, 429, 500, 502, 503, 504):
                raise FetchError(f'HTTP {code}; not retried', attempt) from exc
            delay = retry_delay(header, datetime.now(timezone.utc))
            if delay is not None:
                wait = max(wait, delay)
            message = f'HTTP {code}'
        except (URLError, TimeoutError, ConnectionError, OSError, HTTPException) as exc:
            message = f'{type(exc).__name__}: {exc}'
        if attempt == config['attempts'] or wait > config['max_retry_wait_seconds']:
            raise FetchError(f'{message}; retry budget exhausted', attempt)
        time.sleep(wait)
    raise AssertionError('Unreachable retry loop')
