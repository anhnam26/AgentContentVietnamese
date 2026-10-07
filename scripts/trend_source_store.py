"""Separate source queue/history; never migrates the Trends observation database."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from trend_source_http import SourceError, canonical_url
from trending_store import atomic_write, json_text, utc_text


def open_source_store(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1, 2):
            raise RuntimeError(f'Unsupported source database version: {version}')
        if version == 2:
            return db
        db.executescript('''
            CREATE TABLE IF NOT EXISTS source_urls (
                id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, host TEXT,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT
            );
            CREATE TABLE IF NOT EXISTS source_discoveries (
                url_id INTEGER NOT NULL REFERENCES source_urls(id),
                input_sha256 TEXT NOT NULL, context_json TEXT NOT NULL,
                UNIQUE(url_id, input_sha256, context_json)
            );
            CREATE TABLE IF NOT EXISTS source_fetches (
                id INTEGER PRIMARY KEY, url_id INTEGER NOT NULL REFERENCES source_urls(id),
                fetched_at TEXT NOT NULL, status TEXT NOT NULL, final_url TEXT,
                http_status INTEGER, headers_json TEXT NOT NULL, payload_sha256 TEXT,
                byte_count INTEGER NOT NULL, error TEXT, trace_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS source_fetch_url ON source_fetches(url_id, id);
            CREATE TABLE IF NOT EXISTS source_domain_state (
                host TEXT PRIMARY KEY, last_request REAL NOT NULL DEFAULT 0,
                not_before REAL NOT NULL DEFAULT 0, minimum_delay REAL NOT NULL DEFAULT 2
            );
            PRAGMA user_version=1;
        ''')
        return db
    except BaseException:
        db.close()
        raise


def import_sources(db, entries):
    """Keep malformed URL strings visible; preserve all query/input associations."""
    from urllib.parse import urlsplit
    stamp, ids = utc_text(datetime.now(timezone.utc)), []
    with db:
        for entry in entries:
            value = entry['url']
            error, status, host = None, 'pending', None
            try:
                url = canonical_url(value)
                host = urlsplit(url).hostname
            except SourceError as exc:
                url, error, status = value, str(exc), exc.status
            db.execute('''INSERT INTO source_urls(url, host, first_seen, last_seen, status, error)
                          VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(url) DO UPDATE SET
                          last_seen=excluded.last_seen''', (url, host, stamp, stamp, status, error))
            url_id = db.execute('SELECT id FROM source_urls WHERE url=?', (url,)).fetchone()[0]
            db.execute('INSERT OR IGNORE INTO source_discoveries VALUES (?, ?, ?)',
                       (url_id, entry['input_sha256'], json_text(entry['context'])))
            if url_id not in ids:
                ids.append(url_id)
    return ids


def save_source_fetch(db, output, url_id, response=None, error=None, trace=None):
    digest = None
    if response is not None:
        digest = hashlib.sha256(response.body).hexdigest()
        raw = Path(output) / 'raw_sources' / f'{digest}.html'
        if not raw.exists() or hashlib.sha256(raw.read_bytes()).hexdigest() != digest:
            atomic_write(raw, response.body)
    status = 'html_fetched' if error is None else error.status
    # No Set-Cookie or authentication headers stored or reused.
    headers = {k: v for k, v in response.headers.items() if k in (
        'content-type', 'content-encoding', 'etag', 'last-modified', 'date', 'cache-control')
    } if response is not None else {}
    article_trace = [e for e in (trace or []) if e.get('purpose') == 'article']
    final_url = response.url if response else (article_trace[-1]['url'] if article_trace else None)
    http_status = response.code if response else (article_trace[-1].get('http_status') if article_trace else None)
    with db:
        cursor = db.execute('''INSERT INTO source_fetches
            (url_id, fetched_at, status, final_url, http_status, headers_json,
             payload_sha256, byte_count, error, trace_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (url_id, utc_text(datetime.now(timezone.utc)), status, final_url, http_status,
             json_text(headers), digest, len(response.body) if response else 0,
             str(error) if error else None, json_text(trace or [])))
        db.execute('UPDATE source_urls SET status=?, error=? WHERE id=?',
                   (status, str(error) if error else None, url_id))
    return cursor.lastrowid


class DomainGate:
    """Persist throttle and server cooldown across CLI runs, protected by the output lock."""
    def __init__(self, db, config):
        self.db, self.config = db, config

    def __call__(self, host, delay):
        row = self.db.execute('SELECT * FROM source_domain_state WHERE host=?', (host,)).fetchone()
        now = time.time()
        delay = max(delay, row['minimum_delay']) if row else delay
        wait = max(row['last_request'] + delay, row['not_before']) - now if row else 0
        if wait > self.config['max_retry_wait_seconds']:
            raise SourceError('rate_limited', 'Persisted domain cooldown exceeds wait budget')
        if wait > 0:
            time.sleep(wait)
        with self.db:
            self.db.execute('''INSERT INTO source_domain_state(host, last_request, minimum_delay) VALUES (?, ?, ?)
                ON CONFLICT(host) DO UPDATE SET last_request=excluded.last_request,
                minimum_delay=excluded.minimum_delay''', (host, time.time(), delay))

    def postpone(self, host, delay):
        with self.db:
            self.db.execute('''INSERT INTO source_domain_state(host, not_before) VALUES (?, ?)
                ON CONFLICT(host) DO UPDATE SET not_before=max(not_before, excluded.not_before)''',
                (host, time.time() + delay))


def source_report(db, ids=None):
    rows = db.execute('SELECT * FROM source_urls ORDER BY id').fetchall()
    counts, sources = {}, []
    for row in rows:
        if ids is not None and row['id'] not in ids:
            continue
        item = dict(row)
        counts[item['status']] = counts.get(item['status'], 0) + 1
        latest = db.execute('SELECT * FROM source_fetches WHERE url_id=? ORDER BY id DESC LIMIT 1',
                            (row['id'],)).fetchone()
        item['latest_fetch'] = dict(latest) if latest else None
        if latest:
            item['latest_fetch']['headers'] = json.loads(item['latest_fetch'].pop('headers_json'))
            item['latest_fetch']['trace'] = json.loads(item['latest_fetch'].pop('trace_json'))
        item['fetch_count'] = db.execute('SELECT count(*) FROM source_fetches WHERE url_id=?', (row['id'],)).fetchone()[0]
        item['discoveries'] = [dict(input_sha256=d['input_sha256'], context=json.loads(d['context_json']))
                               for d in db.execute('SELECT * FROM source_discoveries WHERE url_id=?', (row['id'],))]
        sources.append(item)
    return {'schema_version': 1, 'generated_at': utc_text(datetime.now(timezone.utc)),
            'total_urls': len(sources), 'status_counts': counts,
            'warnings': ['HTML retrieval only: not extracted articles or verified facts.',
                         'No approval or publication implied; publisher terms and copyright still apply.',
                         'Retrieval time is not article publication time or evidence of content at the Trends cutoff.'],
            'sources': sources}