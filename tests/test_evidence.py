from pathlib import Path
import tempfile
import unittest

from newsroom.evidence import date_warning, similarity, vietnamese_text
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
        self.assertEqual(self.store.topic('one')['status'], 'needs_review')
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


if __name__ == '__main__':
    unittest.main()
