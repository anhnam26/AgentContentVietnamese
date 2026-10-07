"""Observe the official Trending Now RSS; no article scraping or model calls."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from trending_store import atomic_write, open_store, run_lock, save_fetch, utc_text

ROOT = Path(__file__).resolve().parents[1]
NS = '{https://trends.google.com/trending/rss}'


def clean_text(value):
    return ' '.join(unicodedata.normalize('NFC', value or '').split())


def web_url(value):
    value = clean_text(value)
    try:
        parts = urlsplit(value)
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


def load_config(path):
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    defaults = {'geo': 'VN', 'output': 'runs/trending_daily', 'timeout_seconds': 25,
                'max_response_bytes': 2000000, 'attempts': 3, 'retry_base_seconds': 2,
                'max_retry_wait_seconds': 120, 'collection_interval_minutes': 30,
                'cutoff_local': '18:00', 'stale_after_minutes': 90}
    if not isinstance(config, dict) or set(config) - set(defaults):
        raise ValueError('Config must be an object with supported keys only')
    config = defaults | config
    if not isinstance(config['geo'], str) or not re.fullmatch('[A-Z]{2}', config['geo']):
        raise ValueError('geo must be an uppercase two-letter country code')
    if not isinstance(config['output'], str) or not config['output'].strip():
        raise ValueError('output must be a nonempty path')
    for key, maximum in [('timeout_seconds', 300), ('max_response_bytes', 10000000),
                         ('attempts', 5), ('retry_base_seconds', 60),
                         ('max_retry_wait_seconds', 3600), ('collection_interval_minutes', 1440),
                         ('stale_after_minutes', 1440)]:
        value = config[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f'{key} must be an integer in [1, {maximum}]')
    if not isinstance(config['cutoff_local'], str) or not re.fullmatch(
            r'(?:[01]\d|2[0-3]):[0-5]\d', config['cutoff_local']):
        raise ValueError('cutoff_local must be HH:MM')
    return config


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


def collect(config, output):
    url = f'https://trends.google.com/trending/rss?geo={config["geo"]}'
    payload_hash, attempts = '', 0
    with closing(open_store(Path(output) / 'trends.sqlite')) as db:
        try:
            payload, attempts = fetch_feed(url, config)
            payload_hash = hashlib.sha256(payload).hexdigest()
            atomic_write(Path(output) / 'raw' / (payload_hash + '.xml'), payload)
            items, warnings = parse_feed(payload)
        except (FetchError, ValueError, OSError) as exc:
            attempts = getattr(exc, 'attempts', attempts)
            save_fetch(db, config['geo'], datetime.now(timezone.utc), url,
                       payload_sha256=payload_hash, attempts=attempts, error=str(exc))
            raise
        result = save_fetch(db, config['geo'], datetime.now(timezone.utc), url, items,
                            payload_hash, attempts, warnings)
        return result | {'status': 'ok', 'payload_sha256': payload_hash, 'warnings': warnings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/trending_daily.json')
    parser.add_argument('--output', type=Path, help='Override output directory')
    parser.add_argument('command', choices=['collect'])
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        output = args.output or ROOT / config['output']
        with run_lock(output):
            result = collect(config, output)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        print(f'ERROR: {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())