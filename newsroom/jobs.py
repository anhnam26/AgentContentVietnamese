"""Single-worker jobs with persistent state and restart recovery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import threading
import uuid

from .store import digest, encoded, now

LOCAL = timezone(timedelta(hours=7))
DEFAULT_SCHEDULE = {'enabled': False, 'hour': 19, 'minute': 0, 'max_topics': 3}


class Jobs:
    def __init__(self, store, secret=''):
        self.store, self.secret = store, secret
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='newsroom')
        self.lock = threading.Lock()

    def recover(self):
        self.store.execute("UPDATE jobs SET status='interrupted',error=?,updated_at=? WHERE status IN ('queued','running')",
                           ('Ứng dụng đã dừng giữa tác vụ. Kiểm tra kết quả trước khi chạy lại.', now()))
        self.store.execute("UPDATE provider_requests SET status='ambiguous',error=?,updated_at=? WHERE status='intent'",
                           ('Process interrupted; reconcile before resend', now()))

    def get(self, identifier):
        rows = self.store.query('SELECT * FROM jobs WHERE id=?', (identifier,))
        if not rows:
            raise KeyError('Không tìm thấy tác vụ')
        row = rows[0]
        row['result'] = json.loads(row['result']) if row['result'] else None
        row['events'] = self.store.query('SELECT stage,progress,created_at FROM job_events WHERE job_id=? ORDER BY id', (identifier,))
        return row

    def list(self):
        return [self.get(r['id']) for r in self.store.query('SELECT id FROM jobs ORDER BY rowid DESC LIMIT 50')]

    def submit(self, kind, request, function):
        key = digest({'kind': kind, 'request': request})
        with self.lock:
            for row in self.store.query("SELECT * FROM jobs WHERE status IN ('queued','running')"):
                if json.loads(row['result'] or '{}').get('request_key') == key:
                    return {'job_id': row['id'], 'status': row['status'], 'deduplicated': True}
            identifier, stamp = uuid.uuid4().hex, now()
            self.store.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)',
                               (identifier, kind, 'queued', 'Chờ xử lý', 0, None,
                                encoded({'request_key': key}), stamp, stamp))
            self.store.execute('INSERT INTO job_events(job_id,stage,progress,created_at) VALUES(?,?,?,?)',
                               (identifier, 'Chờ xử lý', 0, stamp))
            self.executor.submit(self._run, identifier, function)
            return {'job_id': identifier, 'status': 'queued'}

    def _run(self, identifier, function):
        def progress(stage, percent):
            stage, percent, stamp = str(stage)[:200], max(0, min(100, int(percent))), now()
            with self.store.connection() as db:
                db.execute('UPDATE jobs SET stage=?,progress=?,updated_at=? WHERE id=?',
                           (stage, percent, stamp, identifier))
                db.execute('INSERT INTO job_events(job_id,stage,progress,created_at) VALUES(?,?,?,?)',
                           (identifier, stage, percent, stamp))
        self.store.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (now(), identifier))
        try:
            result = function(progress)
            progress('Hoàn tất', 100)
            self.store.execute("UPDATE jobs SET status='completed',stage='Hoàn tất',progress=100,result=?,updated_at=? WHERE id=?",
                               (encoded(result), now(), identifier))
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
            if self.secret:
                error = error.replace(self.secret, '[REDACTED]')
            self.store.execute("UPDATE jobs SET status='failed',error=?,updated_at=? WHERE id=?",
                               (error[:1200], now(), identifier))

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)


class Scheduler:
    def __init__(self, store, jobs, prepare):
        self.store, self.jobs, self.prepare = store, jobs, prepare
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name='newsroom-scheduler', daemon=True)

    def configuration(self):
        return self.store.config('schedule', DEFAULT_SCHEDULE.copy())

    def tick(self, current=None):
        current = current or datetime.now(LOCAL)
        config = self.configuration()
        today = current.date().isoformat()
        if not config['enabled'] or (current.hour, current.minute) < (config['hour'], config['minute']):
            return None
        if self.store.config('last_schedule_date') == today:
            return None
        # Reserve the daily intent before launching; a restart cannot silently submit it twice.
        self.store.set_config('last_schedule_date', today)
        return self.jobs.submit('daily_draft', {'date': today}, lambda p: self.prepare(config['max_topics'], p))

    def _loop(self):
        while not self.stop.wait(15):
            try:
                self.tick()
            except Exception as exc:
                self.store.set_config('scheduler_error', type(exc).__name__ + ': ' + str(exc)[:300])

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
