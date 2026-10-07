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