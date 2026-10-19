from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import tempfile
import unittest

from newsroom.evidence import date_warning, import_topics, similarity, vietnamese_text
from newsroom.settings import Settings
from newsroom.store import Store, digest


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.sqlite')
        self.topic = {'id': 'one', 'query': 'thử nghiệm', 'evidence': [{'id': 'P1', 'text': 'Dữ kiện gốc.'}]}
        self.store.put_topic(self.topic)

    def test_source_revision_invalidates_approval_and_dependent_script(self):
        self.store.review('topic', 'one', 'approved')
        self.store.save_briefing({'id': 'b1', 'script': {}, 'quality': {'passed': True},
                                 'topic_revisions': {'one': digest(self.topic['evidence'])}})
        self.store.review('briefing', 'b1', 'approved', stage='script')
        self.topic['evidence'][0]['text'] = 'Dữ kiện đã thay đổi.'
        self.store.put_topic(self.topic)
        self.assertEqual(self.store.topic('one')['status'], 'available')
        self.assertEqual(self.store.briefing('b1')['status'], 'sources_changed')
        with self.assertRaises(ValueError):
            self.store.review('briefing', 'b1', 'approved', stage='script')

    def test_unchanged_import_preserves_review(self):
        self.store.review('topic', 'one', 'approved')
        self.store.put_topic(self.topic)
        self.assertEqual(self.store.topic('one')['status'], 'approved')
        self.assertEqual(len(self.store.topic('one')['review_history']), 1)

    def test_withdrawn_source_review_invalidates_script_approval(self):
        self.store.review('topic', 'one', 'approved')
        self.store.save_briefing({'id': 'b1', 'script': {}, 'quality': {'passed': True},
                                 'topic_revisions': {'one': digest(self.topic['evidence'])}})
        self.store.review('briefing', 'b1', 'approved', stage='script')
        self.assertTrue(self.store.has_approval('b1', 'script'))
        self.store.review('topic', 'one', 'rejected')
        self.assertFalse(self.store.has_approval('b1', 'script'))
        self.assertEqual(self.store.briefing('b1')['status'], 'sources_changed')

    def test_render_finalization_preserves_concurrent_source_invalidation(self):
        self.store.save_briefing({'id': 'b1', 'script': {'title': 'original'},
                                 'topic_revisions': {'one': digest(self.topic['evidence'])}})
        script_hash = digest({'title': 'original'})
        self.store.review('topic', 'one', 'rejected')
        self.store.finalize_render('b1', script_hash, {'video': 'video.mp4', 'duration_seconds': 60})
        self.assertEqual(self.store.briefing('b1')['status'], 'sources_changed')
        with self.assertRaises(ValueError):
            self.store.finalize_render('b1', 'different-script', {'video': 'video.mp4', 'duration_seconds': 60})

    def test_script_rejection_revokes_video_approval(self):
        self.store.review('topic', 'one', 'approved')
        self.store.save_briefing({'id': 'b1', 'script': {}, 'quality': {'passed': True},
                                 'assets': {'video': 'v.mp4'},
                                 'topic_revisions': {'one': digest(self.topic['evidence'])}})
        self.store.review('briefing', 'b1', 'approved', stage='script')
        self.store.review('briefing', 'b1', 'approved', stage='video')
        self.assertTrue(self.store.has_approval('b1', 'video'))
        self.store.review('briefing', 'b1', 'rejected', stage='script')
        self.assertFalse(self.store.has_approval('b1', 'video'))

    def test_empty_topic_and_unrendered_video_cannot_be_approved(self):
        self.store.put_topic({'id': 'empty', 'query': 'rỗng', 'evidence': []})
        with self.assertRaises(ValueError):
            self.store.review('topic', 'empty', 'approved')
        self.store.review('topic', 'one', 'approved')
        self.store.save_briefing({'id': 'b1', 'script': {}, 'quality': {'passed': True},
                                 'topic_revisions': {'one': digest(self.topic['evidence'])}})
        with self.assertRaises(ValueError):
            self.store.review('briefing', 'b1', 'approved', stage='video')

    def test_dates_are_not_guessed_and_headlines_cluster_by_overlap(self):
        self.assertIsNotNone(date_warning(None, 72))
        self.assertIsNotNone(date_warning('2020-01-01T00:00:00+00:00', 72))
        self.assertIsNotNone(date_warning('2099-01-01T00:00:00+00:00', 72))
        self.assertGreater(similarity('Giá lúa gạo hôm nay tại miền Tây', 'Giá lúa gạo tại miền Tây tăng'), .23)
        self.assertLess(similarity('Giá lúa gạo tại miền Tây', 'Công nghệ pin mới'), .23)
        self.assertTrue(vietnamese_text('Thư viện đã tổ chức hoạt động đọc sách cho những người đăng ký trong tuần này.'))
        self.assertFalse(vietnamese_text('The library opened a reading event for local participants this week.'))

    def test_import_preserves_current_feed_membership_and_denies_unproven_training_rights(self):
        settings = Settings(root=Path(self.tmp.name))
        directory = settings.collector
        for folder in ('article_reports', 'source_reports', 'daily'):
            (directory / folder).mkdir(parents=True)
        url = 'https://example.org/news'
        article = {'id': 'A1', 'payload_sha256': 'hash', 'result': {'status': 'article_candidate',
            'title': {'value': 'Thư viện tổ chức đọc sách'}, 'warnings': [],
            'metadata': {'published_candidates': []},
            'paragraphs': [{'id': 'P1', 'text_sha256': 'text-hash',
                            'text': 'Thư viện đã tổ chức hoạt động đọc sách cho những người đăng ký trong tuần này, theo thông tin của ban tổ chức.'}]}}
        report = {'versions': [article], 'status_counts': {'article_candidate': 1},
            'sources': [{'url': url, 'host': 'example.org', 'source_status': 'html_fetched',
                         'extraction': {'article_id': 'A1'}, 'latest_successful_fetched_at': None}]}
        (directory/'article_reports/latest.json').write_text(json.dumps(report), encoding='utf-8')
        source = {'sources': [{'url': url, 'discoveries': [{'context': {'query': 'thư viện'}}]}]}
        (directory/'source_reports/latest.json').write_text(json.dumps(source), encoding='utf-8')
        from scripts.trending_store import open_store, save_fetch
        stamp = datetime.now(timezone.utc)
        with closing(open_store(directory / 'trends.sqlite')) as db:
            save_fetch(db, 'VN', stamp, 'https://trends.google.com/trending/rss?geo=VN',
                       [{'query': 'thư viện', 'normalized_query': 'thư viện', 'news': [{'url': url}]}])
        import_topics(settings, self.store)
        topic = next(t for t in self.store.list_topics() if t['query'] == 'thư viện')
        self.assertTrue(topic['observed_in_latest_feed'])
        self.assertFalse(topic['evidence'][0]['training_eligible'])
        with closing(open_store(directory / 'trends.sqlite')) as db:
            save_fetch(db, 'VN', stamp + timedelta(seconds=1), 'https://trends.google.com/trending/rss?geo=VN', [])
        import_topics(settings, self.store)
        topic = self.store.topic(topic['id'])
        self.assertFalse(topic['observed_in_latest_feed'])


if __name__ == '__main__':
    unittest.main()
