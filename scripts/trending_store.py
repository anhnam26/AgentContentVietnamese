"""SQLite observation history and stdlib-only output locking for daily trends."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile


def utc_text(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Timestamp must include a timezone')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def content_hash(value):
    return hashlib.sha256(json_text(value).encode('utf-8')).hexdigest()


def atomic_write(path, data):
    """Same-directory fsync + replace; supports UTF-8 text and raw RSS bytes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data.encode('utf-8') if isinstance(data, str) else data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def run_lock(directory):
    """Same OS-lock pattern as the pretrain pipeline, without importing torch."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.trending.lock').open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('Another trends command holds this output directory') from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def open_store(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise RuntimeError(f'Unsupported trends database version: {version}')
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript('''
            CREATE TABLE IF NOT EXISTS fetches (
                id INTEGER PRIMARY KEY,
                geo TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                url TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('ok', 'error')),
                payload_sha256 TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                item_count INTEGER NOT NULL,
                warnings_json TEXT NOT NULL,
                error TEXT,
                UNIQUE(geo, fetched_at, status, payload_sha256)
            );
            CREATE INDEX IF NOT EXISTS fetch_time ON fetches(geo, fetched_at);
            CREATE TABLE IF NOT EXISTS trends (
                id INTEGER PRIMARY KEY,
                geo TEXT NOT NULL,
                normalized_query TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                UNIQUE(geo, normalized_query)
            );
            CREATE TABLE IF NOT EXISTS observations (
                fetch_id INTEGER NOT NULL REFERENCES fetches(id),
                trend_id INTEGER NOT NULL REFERENCES trends(id),
                item_sha256 TEXT NOT NULL,
                item_json TEXT NOT NULL,
                PRIMARY KEY(fetch_id, trend_id)
            );
            PRAGMA user_version=1;
        ''')
        return db
    except BaseException:
        db.close()
        raise


def save_fetch(db, geo, fetched_at, url, items=None, payload_sha256='',
               attempts=1, warnings=None, error=None):
    """One transaction; exact replay is idempotent, separate polls retain history."""
    stamp = utc_text(fetched_at)
    status = 'error' if error is not None else 'ok'
    items = [] if error is not None else (items or [])
    with db:
        cursor = db.execute('''
            INSERT OR IGNORE INTO fetches
            (geo, fetched_at, url, status, payload_sha256, attempts, item_count, warnings_json, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (geo, stamp, url, status, payload_sha256, attempts, len(items),
              json_text(warnings or []), error))
        row = db.execute('''SELECT id FROM fetches WHERE geo=? AND fetched_at=?
                            AND status=? AND payload_sha256=?''',
                         (geo, stamp, status, payload_sha256)).fetchone()
        if cursor.rowcount == 0:
            return {'fetch_id': row['id'], 'inserted': False, 'items': len(items)}
        for item in items:
            db.execute('''INSERT INTO trends(geo, normalized_query, first_seen, last_seen)
                          VALUES (?, ?, ?, ?)
                          ON CONFLICT(geo, normalized_query) DO UPDATE SET
                          first_seen=min(first_seen, excluded.first_seen),
                          last_seen=max(last_seen, excluded.last_seen)''',
                       (geo, item['normalized_query'], stamp, stamp))
            trend = db.execute('SELECT id FROM trends WHERE geo=? AND normalized_query=?',
                               (geo, item['normalized_query'])).fetchone()
            db.execute('INSERT INTO observations VALUES (?, ?, ?, ?)',
                       (row['id'], trend['id'], content_hash(item), json_text(item)))
    return {'fetch_id': row['id'], 'inserted': True, 'items': len(items)}


def build_report(db, geo, start, end, now, interval_minutes=30, stale_minutes=90):
    """Report observations in (start, end], not estimated daily search totals."""
    if end <= start:
        raise ValueError('Report end must be after start')
    start_text, end_text = utc_text(start), utc_text(min(end, now))
    fetches = [dict(row) for row in db.execute('''
        SELECT * FROM fetches WHERE geo=? AND fetched_at>? AND fetched_at<=?
        ORDER BY fetched_at, id
    ''', (geo, start_text, end_text))]
    latest = db.execute('''SELECT fetched_at FROM fetches WHERE geo=? AND status='ok'
                           AND fetched_at<=? ORDER BY fetched_at DESC LIMIT 1''',
                        (geo, end_text)).fetchone()
    rows = db.execute('''
        SELECT t.id, t.normalized_query, f.fetched_at, o.item_sha256, o.item_json
        FROM observations o JOIN fetches f ON f.id=o.fetch_id JOIN trends t ON t.id=o.trend_id
        WHERE f.geo=? AND f.fetched_at>? AND f.fetched_at<=?
        ORDER BY f.fetched_at, f.id, t.id
    ''', (geo, start_text, end_text)).fetchall()
    by_query = {}
    for row in rows:
        key = row['normalized_query']
        item = json.loads(row['item_json'])
        if key not in by_query:
            seen = db.execute('''
                SELECT min(f.fetched_at), max(f.fetched_at) FROM observations o
                JOIN fetches f ON f.id=o.fetch_id
                WHERE o.trend_id=? AND f.fetched_at<=?
            ''', (row['id'], end_text)).fetchone()
            by_query[key] = {
                'normalized_query': key, 'first_seen': seen[0], 'last_seen': seen[1],
                'window_first_seen': row['fetched_at'], 'window_last_seen': row['fetched_at'],
                'observation_count': 0, 'versions': [], 'related_news': [],
                'max_observed_traffic_estimate': None,
            }
        trend = by_query[key]
        trend['query'] = item['query']
        trend['latest_item'] = item
        trend['window_last_seen'] = row['fetched_at']
        trend['observation_count'] += 1
        value = item['approx_traffic_value']
        if value is not None:
            trend['max_observed_traffic_estimate'] = max(
                trend['max_observed_traffic_estimate'] or 0, value)
        if row['item_sha256'] not in trend['versions']:
            trend['versions'].append(row['item_sha256'])
        urls = {news['url'] for news in trend['related_news']}
        for news in item['news']:
            if news['url'] not in urls:
                trend['related_news'].append(news)
                urls.add(news['url'])
    trends = sorted(by_query.values(), key=lambda item: (
        -(item['max_observed_traffic_estimate'] or 0), item['normalized_query']))
    latest_time = datetime.fromisoformat(latest[0]) if latest else None
    effective_end = min(end, now)
    age = max(0, (effective_end - latest_time).total_seconds() / 60) if latest_time else None
    successful_times = sorted({datetime.fromisoformat(row['fetched_at'])
                               for row in fetches if row['status'] == 'ok'})
    points = [start] + successful_times + [effective_end]
    gaps = []
    if effective_end > start:
        for left, right in zip(points, points[1:]):
            minutes = (right - left).total_seconds() / 60
            if minutes > interval_minutes * 1.5:
                gaps.append({'from': utc_text(left), 'to': utc_text(right),
                             'minutes': round(minutes, 2)})
    warnings = [
        'RSS observations may not cover all Google Trends topics.',
        'Search interest is not factual evidence or a public-opinion poll.',
        'Traffic values are estimates; repeated observations must not be added.',
        'first_seen/last_seen are collector observations, not event start/end.',
        'News titles and URLs have not been fact-checked or fetched as articles.',
    ]
    if now < end:
        warnings.append('PROVISIONAL: report generated before the cutoff.')
    if not fetches:
        warnings.append('No collection attempts in the report window.')
    if age is None or age > stale_minutes:
        warnings.append('STALE: no recent successful collection at the report cutoff/as-of time.')
    if gaps:
        warnings.append('Collection gaps detected; do not claim full daily coverage.')
    if any(row['status'] == 'error' for row in fetches):
        warnings.append('Some collection attempts failed; see fetches for details.')
    for row in fetches:
        row['warnings'] = json.loads(row.pop('warnings_json'))
    return {
        'schema_version': 1, 'geo': geo, 'generated_at': utc_text(now),
        'window_start_exclusive': utc_text(start), 'window_end_inclusive': utc_text(end),
        'as_of': utc_text(effective_end), 'provisional': now < end,
        'latest_success_at': utc_text(latest_time) if latest_time else None,
        'minutes_since_success_at_as_of': round(age, 2) if age is not None else None,
        'stale': age is None or age > stale_minutes,
        'successful_fetches': sum(row['status'] == 'ok' for row in fetches),
        'failed_fetches': sum(row['status'] == 'error' for row in fetches),
        'collection_gaps': gaps, 'warnings': warnings, 'fetches': fetches,
        'trends': trends,
    }