from datetime import datetime
import hashlib
from pathlib import Path
import tempfile
import threading
import time
import unittest

from fastapi.testclient import TestClient

from newsroom.api import create_app
from newsroom.jobs import Jobs, LOCAL, Scheduler
from newsroom.settings import Settings
from newsroom.store import Store, now


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(root=Path(self.tmp.name))
        self.app = create_app(self.settings)
        self.client = self.enterContext(TestClient(self.app))
        for n in range(3):
            self.app.state.store.put_topic({'id': f't{n}', 'query': f'Chủ đề {n}', 'score': 50,
                'article_count': 1, 'risks': [], 'evidence': [{'id': f'P{n}',
                'title': f'Hoạt động đọc sách {n}', 'text': f'Tình huống hư cấu: thư viện {n} tổ chức hoạt động đọc sách vào sáng chủ nhật cho người đăng ký.'}]})

    def test_health_has_no_publishing_and_cross_origin_blocked(self):
        response = self.client.get('/api/health')
        self.assertFalse(response.json()['publishing_enabled'])
        self.assertIn('frame-ancestors', response.headers['Content-Security-Policy'])
        self.assertEqual(self.client.post('/api/backup', headers={'origin': 'https://evil.invalid'}).status_code, 403)
        self.assertEqual(self.client.get('/api/status').json()['provider']['configured'], False)

    def test_extractive_job_returns_text_without_manual_approval(self):
        response = self.client.post('/api/briefings', json={'topic_ids': ['t0', 't1', 't2'], 'mode': 'extractive'})
        self.assertEqual(response.status_code, 202)
        identifier = response.json()['job_id']
        for _ in range(100):
            job = self.client.get('/api/jobs/' + identifier).json()
            if job['status'] in ('completed', 'failed'):
                break
            time.sleep(.02)
        self.assertEqual(job['status'], 'completed', job)
        bid = job['result']['briefing_id']
        brief = self.client.get('/api/briefings/' + bid).json()
        self.assertEqual(brief['status'], 'text_ready')
        self.assertFalse(brief['quality']['human_review_required'])
        self.assertEqual(brief['review_history'], [])
        self.assertEqual(self.client.post(f'/api/briefings/{bid}/review', json={'decision': 'approved'}).status_code, 400)
        for n in range(3):
            self.assertEqual(self.client.post(f'/api/topics/t{n}/review', json={'decision': 'approved'}).status_code, 200)
        self.assertEqual(self.client.post(f'/api/briefings/{bid}/review', json={'decision': 'approved'}).status_code, 200)
        self.assertEqual(self.client.get(f'/api/assets/{bid}/newsroom.sqlite').status_code, 404)
        script = brief['script']
        script['title'] = 'Bản tin đã biên tập'
        response = self.client.put(f'/api/briefings/{bid}/script', json={'script': script})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 'text_ready')
        self.assertFalse(self.app.state.store.has_approval(bid, 'script'))

    def test_invalid_inputs_do_not_start_jobs(self):
        self.assertEqual(self.client.post('/api/collect', json={'max_urls': 0}).status_code, 422)
        self.assertEqual(self.client.post('/api/briefings', json={'topic_ids': ['unknown']}).status_code, 404)
        self.assertEqual(self.client.put('/api/scheduler', json={'enabled': True, 'hour': 25}).status_code, 422)
        self.assertEqual(self.client.get('/api/scheduler').json()['enabled'], False)
        self.assertEqual(self.client.post('/api/prepare', json={'max_topics': 0}).status_code, 422)

    def test_asset_generation_and_checksum_are_enforced(self):
        bid, generation = 'asset-test', 'a' * 32
        folder = self.settings.output / 'assets' / bid / generation
        folder.mkdir(parents=True)
        payload = b'original audio bytes'
        path = folder / 'audio.wav'
        path.write_bytes(payload)
        self.app.state.store.save_briefing({'id': bid, 'assets': {'generation': generation,
            'assets': [{'filename': 'audio.wav', 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}]}})
        url = f'/api/assets/{bid}/{generation}--audio.wav'
        self.assertEqual(self.client.get(url).content, payload)
        self.assertEqual(self.client.get(f'/api/assets/{bid}/audio.wav').status_code, 404)
        path.write_bytes(b'changed')
        self.assertEqual(self.client.get(url).status_code, 409)


class JobTests(unittest.TestCase):
    def test_active_deduplication_failure_redaction_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'db.sqlite')
            jobs = Jobs(store, 'secret-key')
            gate = threading.Event()
            def run(progress):
                gate.wait(2)
                raise ValueError('secret-key')
            one = jobs.submit('test', {}, run)
            two = jobs.submit('test', {}, run)
            self.assertEqual(one['job_id'], two['job_id'])
            gate.set()
            for _ in range(100):
                result = jobs.get(one['job_id'])
                if result['status'] == 'failed':
                    break
                time.sleep(.01)
            self.assertNotIn('secret-key', result['error'])
            jobs.executor.shutdown(wait=True)
            store.execute("UPDATE jobs SET status='running'")
            jobs.recover()
            self.assertEqual(jobs.get(one['job_id'])['status'], 'interrupted')

    def test_daily_scheduler_is_once_per_local_day_and_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'db.sqlite')
            jobs = Jobs(store)
            scheduler = Scheduler(store, jobs, lambda n,p: {'n': n})
            stamp = datetime(2026, 10, 17, 19, 0, tzinfo=LOCAL)
            self.assertIsNone(scheduler.tick(stamp))
            store.set_config('schedule', {'enabled': True, 'hour': 19, 'minute': 0, 'max_topics': 3})
            self.assertIsNotNone(scheduler.tick(stamp))
            self.assertIsNone(scheduler.tick(stamp))
            jobs.executor.shutdown(wait=True)


if __name__ == '__main__':
    unittest.main()
