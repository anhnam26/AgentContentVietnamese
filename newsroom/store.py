"""Durable workflow state, immutable source revisions, and audit events."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


SCHEMA = '''
CREATE TABLE IF NOT EXISTS topics(id TEXT PRIMARY KEY, query TEXT NOT NULL, revision TEXT NOT NULL,
    data TEXT NOT NULL, status TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS briefings(id TEXT PRIMARY KEY, data TEXT NOT NULL, status TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
    stage TEXT NOT NULL, progress INTEGER NOT NULL, error TEXT, result TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL, stage TEXT NOT NULL, decision TEXT NOT NULL,
    notes TEXT NOT NULL, revision TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS provider_requests(id TEXT PRIMARY KEY, cache_key TEXT NOT NULL,
    model TEXT NOT NULL, status TEXT NOT NULL, intent TEXT NOT NULL, response TEXT,
    error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS provider_cache ON provider_requests(cache_key,created_at);
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_events(id INTEGER PRIMARY KEY, job_id TEXT NOT NULL,
    stage TEXT NOT NULL, progress INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id,id);
'''


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError('Unsupported newsroom database schema')
            db.executescript(SCHEMA)
            db.execute('PRAGMA user_version=1')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA busy_timeout=30000')
        try:
            with db:
                yield db
        finally:
            db.close()

    def query(self, sql, args=()):
        with self.connection() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def execute(self, sql, args=()):
        with self.connection() as db:
            db.execute(sql, args)

    def list_topics(self):
        return [json.loads(r['data']) | {'status': r['status'], 'updated_at': r['updated_at']}
                for r in self.query('SELECT * FROM topics ORDER BY updated_at DESC, id')]

    def topic(self, identifier):
        rows = self.query('SELECT * FROM topics WHERE id=?', (identifier,))
        if not rows:
            raise KeyError('Không tìm thấy chủ đề')
        r = rows[0]
        return json.loads(r['data']) | {'status': r['status'], 'updated_at': r['updated_at'],
                                       'review_history': self.reviews('topic', identifier)}

    def put_topic(self, data):
        revision = digest(data['evidence'])
        identifier = data['id']
        with self.connection() as db:
            old = db.execute('SELECT revision,status FROM topics WHERE id=?', (identifier,)).fetchone()
            status = old['status'] if old and old['revision'] == revision else 'available'
            db.execute('INSERT INTO topics VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'query=excluded.query,revision=excluded.revision,data=excluded.data,'
                       'status=excluded.status,updated_at=excluded.updated_at',
                       (identifier, data['query'], revision, encoded(data), status, now()))
            if old and old['revision'] != revision:
                for row in db.execute('SELECT id,data FROM briefings').fetchall():
                    brief = json.loads(row['data'])
                    if identifier in brief.get('topic_revisions', {}):
                        db.execute('UPDATE briefings SET status=?,updated_at=? WHERE id=?',
                                   ('sources_changed', now(), row['id']))

    def reviews(self, kind, identifier):
        return self.query('SELECT * FROM reviews WHERE entity_type=? AND entity_id=? ORDER BY id',
                          (kind, identifier))

    def review(self, kind, identifier, decision, notes='', stage='evidence'):
        if decision not in ('approved', 'rejected', 'changes_requested'):
            raise ValueError('Quyết định duyệt không hợp lệ')
        if len(notes) > 4000:
            raise ValueError('Ghi chú quá dài')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            table = 'topics' if kind == 'topic' else 'briefings'
            row = db.execute(f'SELECT * FROM {table} WHERE id=?', (identifier,)).fetchone()
            if not row:
                raise KeyError('Không tìm thấy nội dung cần duyệt')
            obj = json.loads(row['data'])
            if kind == 'topic':
                if decision == 'approved' and not obj['evidence']:
                    raise ValueError('Chủ đề chưa có đoạn nguồn để duyệt')
                stage, revision, state = 'evidence', row['revision'], decision
                if decision != 'approved':
                    for brief_row in db.execute('SELECT id,data FROM briefings').fetchall():
                        if identifier in json.loads(brief_row['data']).get('topic_revisions', {}):
                            db.execute('UPDATE briefings SET status=?,updated_at=? WHERE id=?',
                                       ('sources_changed', now(), brief_row['id']))
            else:
                if stage not in ('script', 'video'):
                    raise ValueError('Giai đoạn duyệt không hợp lệ')
                if decision == 'approved':
                    self._require_sources(db, obj)
                    if not obj.get('quality', {}).get('passed'):
                        raise ValueError('Kịch bản chưa vượt kiểm tra nguồn')
                    if stage == 'video':
                        previous = db.execute("SELECT * FROM reviews WHERE entity_type='briefing' AND entity_id=? AND stage='script' ORDER BY id DESC LIMIT 1", (identifier,)).fetchone()
                        if not obj.get('assets') or not previous or previous['decision'] != 'approved' or previous['revision'] != digest(obj.get('script')):
                            raise ValueError('Cần duyệt kịch bản và dựng video trước')
                revision = digest(obj.get('assets') if stage == 'video' else obj.get('script'))
                state = f'{stage}_{decision}'
            db.execute('INSERT INTO reviews(entity_type,entity_id,stage,decision,notes,revision,created_at) '
                       'VALUES(?,?,?,?,?,?,?)', (kind, identifier, stage, decision, notes, revision, now()))
            db.execute(f'UPDATE {table} SET status=?,updated_at=? WHERE id=?', (state, now(), identifier))
        return {'id': identifier, 'status': state}

    def require_current_sources(self, brief):
        with self.connection() as db:
            self._require_sources(db, brief)

    @staticmethod
    def _require_sources(db, brief):
        if not brief.get('topic_revisions'):
            raise ValueError('Bản tin chưa liên kết hồ sơ nguồn')
        for identifier, revision in brief.get('topic_revisions', {}).items():
            topic = db.execute('SELECT status,revision FROM topics WHERE id=?', (identifier,)).fetchone()
            if not topic or topic['status'] != 'approved' or topic['revision'] != revision:
                raise ValueError('Nguồn chưa được duyệt hoặc đã thay đổi; hãy kiểm tra lại')

    def has_approval(self, identifier, stage):
        rows = [r for r in self.reviews('briefing', identifier) if r['stage'] == stage]
        obj = self.briefing(identifier)
        try:
            self.require_current_sources(obj)
        except ValueError:
            return False
        if stage == 'video' and not self.has_approval(identifier, 'script'):
            return False
        revision = digest(obj.get('assets') if stage == 'video' else obj.get('script'))
        return bool(rows and rows[-1]['decision'] == 'approved' and rows[-1]['revision'] == revision)

    def save_briefing(self, obj, status='text_ready'):
        stamp = now()
        with self.connection() as db:
            db.execute('INSERT INTO briefings VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'data=excluded.data,status=excluded.status,updated_at=excluded.updated_at',
                       (obj['id'], encoded(obj), status, obj.get('created_at', stamp), stamp))

    def finalize_render(self, identifier, expected_script, assets):
        """Attach immutable render results while atomically preserving source invalidation."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM briefings WHERE id=?', (identifier,)).fetchone()
            if not row:
                raise KeyError('Không tìm thấy bản tin')
            obj = json.loads(row['data'])
            if digest(obj['script']) != expected_script:
                raise ValueError('Kịch bản đã thay đổi trong lúc dựng; hãy dựng lại')
            changed = row['status'] == 'sources_changed'
            for topic_id, revision in obj['topic_revisions'].items():
                topic = db.execute('SELECT revision FROM topics WHERE id=?', (topic_id,)).fetchone()
                changed = changed or not topic or topic['revision'] != revision
            obj['assets'] = assets
            obj['duration_seconds'] = assets['duration_seconds']
            prefix = assets.get('generation', '')
            filename = (prefix + '--' if prefix else '') + assets['video']
            obj['video_url'] = f'/api/assets/{identifier}/{filename}'
            status = 'sources_changed' if changed else 'completed'
            db.execute('UPDATE briefings SET data=?,status=?,updated_at=? WHERE id=?',
                       (encoded(obj), status, now(), identifier))
        return {'briefing_id': identifier, 'video_url': obj['video_url'],
                'duration_seconds': assets['duration_seconds']}

    def revise_script(self, identifier, script, expected_revisions, quality):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM briefings WHERE id=?', (identifier,)).fetchone()
            if not row:
                raise KeyError('Không tìm thấy bản tin')
            obj = json.loads(row['data'])
            for topic_id, revision in expected_revisions.items():
                topic = db.execute('SELECT revision FROM topics WHERE id=?', (topic_id,)).fetchone()
                if not topic or topic['revision'] != revision:
                    raise ValueError('Nguồn thay đổi trong lúc sửa; hãy mở lại bản tin')
            obj['script'] = script
            obj['title'] = script['title']
            obj['quality'] = quality
            obj['assets'] = {}
            obj.pop('video_url', None)
            obj.pop('duration_seconds', None)
            obj['topic_revisions'] = expected_revisions
            db.execute('UPDATE briefings SET data=?,status=?,updated_at=? WHERE id=?',
                       (encoded(obj), 'text_ready', now(), identifier))
            db.execute('INSERT INTO reviews(entity_type,entity_id,stage,decision,notes,revision,created_at) VALUES(?,?,?,?,?,?,?)',
                       ('briefing', identifier, 'script', 'changes_requested', 'Biên tập viên cập nhật kịch bản; thu hồi duyệt/video cũ', digest(script), now()))
        return self.briefing(identifier)

    def briefing(self, identifier):
        rows = self.query('SELECT * FROM briefings WHERE id=?', (identifier,))
        if not rows:
            raise KeyError('Không tìm thấy bản tin')
        r = rows[0]
        return json.loads(r['data']) | {'status': r['status'], 'created_at': r['created_at'],
                                       'updated_at': r['updated_at'],
                                       'review_history': self.reviews('briefing', identifier)}

    def briefings(self):
        return [self.briefing(r['id']) for r in self.query('SELECT id FROM briefings ORDER BY created_at DESC')]

    def config(self, key, default=None):
        rows = self.query('SELECT value FROM config WHERE key=?', (key,))
        return json.loads(rows[0]['value']) if rows else default

    def set_config(self, key, value):
        self.execute('INSERT INTO config VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, encoded(value)))

    def backup(self):
        target = self.path.parent / 'backups' / f'newsroom-{uuid.uuid4().hex}.sqlite'
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as source, closing(sqlite3.connect(target)) as dest:
            source.backup(dest)
            if dest.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup integrity check failed')
        return {'file': str(target), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
