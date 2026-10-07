"""Versioned offline extraction alongside source history; transactional v1 -> v2."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid

from trend_article_extract import EXTRACTOR_VERSION
from trending_store import content_hash, json_text, utc_text


def migrate_articles(db, path):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version == 2:
        return None
    if version != 1:
        raise RuntimeError(f'Expected source schema 1 or 2, got {version}')
    if db.in_transaction:
        raise RuntimeError('Migration requires no open transaction')
    path = Path(path)
    directory = path.parent / 'backups'
    directory.mkdir(parents=True, exist_ok=True)
    backup = directory / f'sources-v1-{uuid.uuid4().hex}.sqlite'
    try:
        with closing(sqlite3.connect(backup)) as target:
            db.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Source backup integrity check failed')
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    statements = [
        '''CREATE TABLE article_versions (
            id TEXT PRIMARY KEY, url_id INTEGER NOT NULL REFERENCES source_urls(id),
            payload_sha256 TEXT NOT NULL, content_type TEXT NOT NULL,
            extractor_version TEXT NOT NULL, created_at TEXT NOT NULL,
            status TEXT NOT NULL, result_json TEXT NOT NULL,
            UNIQUE(url_id, payload_sha256, content_type, extractor_version))''',
        '''CREATE TABLE article_paragraphs (
            id TEXT PRIMARY KEY, article_id TEXT NOT NULL REFERENCES article_versions(id),
            ordinal INTEGER NOT NULL, text TEXT NOT NULL, text_sha256 TEXT NOT NULL,
            kind TEXT NOT NULL, dom_path TEXT NOT NULL, UNIQUE(article_id, ordinal))''',
        '''CREATE TABLE article_extractions (
            id INTEGER PRIMARY KEY, fetch_id INTEGER NOT NULL REFERENCES source_fetches(id),
            extractor_version TEXT NOT NULL, processed_at TEXT NOT NULL, status TEXT NOT NULL,
            article_id TEXT REFERENCES article_versions(id), error TEXT)''',
        'CREATE INDEX article_extraction_fetch ON article_extractions(fetch_id, extractor_version, id)',
        'PRAGMA user_version=2',
    ]
    try:
        db.execute('BEGIN IMMEDIATE')
        for statement in statements:
            db.execute(statement)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return str(backup)


def save_extraction(db, fetch, content_type, result=None, error=None):
    stamp = utc_text(datetime.now(timezone.utc))
    article_id = None
    status = 'extraction_error'
    with db:
        if result is not None:
            article_id = 'A-' + content_hash([fetch['url_id'], fetch['payload_sha256'],
                                            content_type, EXTRACTOR_VERSION])
            result = json.loads(json_text(result))
            result['article_id'] = article_id
            result['source_id'] = fetch['url_id']
            result['payload_sha256'] = fetch['payload_sha256']
            for paragraph in result['paragraphs']:
                paragraph['id'] = f'{article_id}-P{paragraph["ordinal"]:04d}'
            status = result['status']
            encoded = json_text(result)
            existing = db.execute('SELECT result_json FROM article_versions WHERE id=?', (article_id,)).fetchone()
            if existing and existing['result_json'] != encoded:
                raise RuntimeError('Extractor output changed without a version bump')
            db.execute('''INSERT OR IGNORE INTO article_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                       (article_id, fetch['url_id'], fetch['payload_sha256'], content_type,
                        EXTRACTOR_VERSION, stamp, status, encoded))
            for part in result['paragraphs']:
                db.execute('INSERT OR IGNORE INTO article_paragraphs VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (part['id'], article_id, part['ordinal'], part['text'], part['text_sha256'],
                            part['kind'], part['dom_path']))
        db.execute('INSERT INTO article_extractions(fetch_id, extractor_version, processed_at, status, article_id, error) '
                   'VALUES (?, ?, ?, ?, ?, ?)',
                   (fetch['id'], EXTRACTOR_VERSION, stamp, status, article_id, error))
    return article_id


def eligible_fetches(db, retry_errors=False):
    return db.execute('''SELECT f.*, e.status AS extraction_status FROM source_fetches f
        LEFT JOIN article_extractions e ON e.id=(SELECT max(id) FROM article_extractions
            WHERE fetch_id=f.id AND extractor_version=?)
        WHERE f.status='html_fetched' AND (e.id IS NULL OR (? AND e.status='extraction_error'))
        ORDER BY f.id''', (EXTRACTOR_VERSION, retry_errors)).fetchall()


def article_report(db):
    versions = []
    for row in db.execute('SELECT * FROM article_versions ORDER BY created_at, id'):
        item = dict(row)
        item['result'] = json.loads(item.pop('result_json'))
        item['fetches'] = [dict(r) for r in db.execute('''SELECT f.id, f.fetched_at, f.final_url,
            e.processed_at FROM article_extractions e JOIN source_fetches f ON f.id=e.fetch_id
            WHERE e.article_id=? ORDER BY e.id''', (row['id'],))]
        versions.append(item)
    sources, counts = [], {}
    for row in db.execute('SELECT id, url, host, status FROM source_urls ORDER BY id'):
        item = dict(row)
        item['source_status'] = item.pop('status')
        latest = db.execute("SELECT * FROM source_fetches WHERE url_id=? AND status='html_fetched' ORDER BY id DESC LIMIT 1",
                            (row['id'],)).fetchone()
        extraction = (db.execute('''SELECT * FROM article_extractions WHERE fetch_id=?
                         AND extractor_version=? ORDER BY id DESC LIMIT 1''',
                         (latest['id'], EXTRACTOR_VERSION)).fetchone() if latest else None)
        item['latest_successful_fetch_id'] = latest['id'] if latest else None
        item['latest_successful_fetched_at'] = latest['fetched_at'] if latest else None
        item['extraction'] = dict(extraction) if extraction else None
        item['extraction_status'] = extraction['status'] if extraction else ('pending' if latest else 'no_html')
        counts[item['extraction_status']] = counts.get(item['extraction_status'], 0) + 1
        sources.append(item)
    return {'schema_version': 1, 'extractor_version': EXTRACTOR_VERSION,
            'generated_at': utc_text(datetime.now(timezone.utc)), 'status_counts': counts,
            'pending_fetches': len(eligible_fetches(db)), 'sources': sources, 'versions': versions,
            'warnings': ['Extraction candidates only; not verified facts or approved evidence.',
                         'Metadata candidates retain conflicts/unknown timezones; RSS and retrieval dates are not publication dates.',
                         'Latest successful HTML may be historical when the current source status is a failure.',
                         'Main body only; lead outside the selected body may be missing. Publisher rights still apply.']}