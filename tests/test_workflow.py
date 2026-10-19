from datetime import datetime, timezone
from contextlib import closing
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from newsroom.api import create_app
from newsroom.jobs import Jobs
from newsroom.settings import Settings
from newsroom.store import Store
from newsroom.pipeline import make_briefing
from newsroom.workflow import process


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(root=Path(self.tmp.name))
        self.app = create_app(self.settings)
        self.client = self.enterContext(TestClient(self.app))

    def test_trends_are_visible_without_article_extraction(self):
        from scripts.trending_store import open_store, save_fetch
        with closing(open_store(self.settings.collector / 'trends.sqlite')) as db:
            stamp = datetime.now(timezone.utc)
            save_fetch(db, 'VN', stamp, 'https://trends.google.com/trending/rss?geo=VN', [
                {'query': 'thư viện', 'normalized_query': 'thư viện', 'approx_traffic_raw': '1000+',
                 'feed_published_at': stamp.isoformat(), 'news': [
                     {'title': 'Ngày đọc sách', 'url': 'https://example.org/news', 'source': 'Nguồn mẫu'}]}])
        response = self.client.get('/api/trends')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['trends'][0]['query'], 'thư viện')
        self.assertEqual(data['trends'][0]['topic_ids'], [])
        self.assertEqual(data['trends'][0]['traffic'], '1000+')
        self.assertTrue(data['updated_at'])

    def test_unknown_or_duplicate_selection_does_not_start_work(self):
        response = self.client.post('/api/process', json={'trend_ids': ['unknown']})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get('/api/jobs').json()['jobs'], [])

    def test_job_history_survives_reopening_database(self):
        jobs = self.app.state.jobs
        def process(progress):
            progress('Học sinh viết', 30)
            progress('Teacher sửa', 60)
            return {'text': 'Kết quả cuối'}
        identifier = jobs.submit('process', {}, process)['job_id']
        jobs.executor.shutdown(wait=True)
        other = Jobs(Store(self.settings.database))
        self.addCleanup(other.close)
        row = other.get(identifier)
        self.assertEqual(row['status'], 'completed')
        self.assertEqual([e['stage'] for e in row['events']],
                         ['Chờ xử lý', 'Học sinh viết', 'Teacher sửa', 'Hoàn tất'])
        self.assertTrue(all(e['created_at'] for e in row['events']))

    def test_student_teacher_output_keeps_original_and_final_without_approvals(self):
        store = self.app.state.store
        evidence = {'id': 'P1', 'title': 'Thư viện tổ chức đọc sách',
                    'text': 'Thư viện đã tổ chức hoạt động đọc sách cho 15 người đăng ký trong ngày hôm nay.',
                    'url': 'https://example.org/news'}
        store.put_topic({'id': 't1', 'query': 'thư viện', 'risks': [], 'evidence': [evidence]})
        class Teacher:
            def complete(self, messages, **kwargs):
                payload = json.loads(messages[1]['content'])
                self.payload = payload
                script = payload['template']
                sentence = 'Trong ngày hôm nay, thư viện đã tổ chức đọc sách cho 15 người đăng ký.'
                if len(messages) == 2:
                    sentence = sentence.replace('15', '999')
                script['items'][0]['narration'] = sentence
                return {'request_id': 'receipt', 'model': 'test:free', 'text': json.dumps({
                    'critique': {'summary': 'Sửa số người theo nguồn'},
                    'items': [{'topic_id': 't1', 'sentences': [{'text': sentence, 'evidence_id': 'P1',
                                                             'quote': evidence['text']}]}]})}
        teacher = Teacher()
        with patch('newsroom.student.student_draft', return_value={'text': 'Thư viện có 99 người.'}):
            result = make_briefing(self.settings, store, teacher, ['t1'])
        brief = store.briefing(result['briefing_id'])
        self.assertEqual(brief['status'], 'text_ready')
        self.assertEqual(brief['student_draft']['text'], 'Thư viện có 99 người.')
        self.assertIn('15 người', brief['script']['items'][0]['narration'])
        self.assertEqual(brief['review_history'], [])
        self.assertTrue(brief['quality']['teacher_used'])
        self.assertEqual(brief['mode'], 'student_teacher')
        self.assertEqual(len(brief['teacher_review']['attempts']), 2)
        self.assertEqual(brief['script']['items'][0]['narration'],
                         'Trong ngày hôm nay, thư viện đã tổ chức đọc sách cho 15 người đăng ký.')
        self.assertEqual(teacher.payload['sources'][0]['query'], 'thư viện')

    def test_learning_failure_keeps_completed_text_accessible(self):
        store = self.app.state.store
        store.save_briefing({'id': 'final', 'script': {'title': 'Kết quả'}, 'assets': {}})
        topic = {'id': 't1', 'query': 'thư viện', 'score': 50, 'observed_in_latest_feed': True,
                 'evidence': [{'text': 'Thư viện đã tổ chức hoạt động đọc sách cho người đăng ký.',
                               'published_at': datetime.now(timezone.utc).isoformat(),
                               'fetched_at': datetime.now(timezone.utc).isoformat()}]}
        store.put_topic(topic)
        snapshot = {'stale': False, 'trends': [{'id': 'x', 'query': 'thư viện'}]}
        with patch('newsroom.workflow.selected_trends', return_value=(snapshot, snapshot['trends'])), \
             patch('newsroom.workflow.collect_fresh', return_value={}), \
             patch('newsroom.workflow.make_briefing', return_value={'briefing_id': 'final'}), \
             patch('newsroom.learning.observe_feedback', side_effect=ValueError('bad dataset')):
            result = process(self.settings, store, None, {'render_video': False}, lambda *_: None)
        self.assertEqual(result['briefing_id'], 'final')
        self.assertEqual(result['learning']['status'], 'failed')
        self.assertEqual(store.briefing('final')['status'], 'text_ready')


if __name__ == '__main__':
    unittest.main()
