from pathlib import Path
import tempfile
import unittest

from newsroom.store import Store, digest
from scripts.newsroom_feedback import feedback_record, group_related


class FeedbackTests(unittest.TestCase):
    def test_shared_topics_stay_in_one_split_group(self):
        records = [{'provenance': {'topic_ids': topics}} for topics in (['a','b'], ['b','c'], ['z'])]
        grouped = group_related(records)
        self.assertEqual(grouped[0]['group_id'], grouped[1]['group_id'])
        self.assertNotEqual(grouped[0]['group_id'], grouped[2]['group_id'])

    def test_approval_alone_does_not_authorize_training(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'db.sqlite')
            topic = {'id': 't1', 'query': 'x', 'evidence': [{'id': 'P1', 'text': 'Nguồn hư cấu.', 'training_eligible': False}]}
            store.put_topic(topic)
            store.review('topic', 't1', 'approved')
            store.save_briefing({'id': 'b1', 'script': {}, 'student_draft': {'text': 'x'},
                                 'quality': {'passed': True}, 'topic_revisions': {'t1': digest(topic['evidence'])},
                                 'teacher_review': {'status': 'completed', 'request_id': 'test-request'}})
            store.review('briefing', 'b1', 'approved', stage='script')
            with self.assertRaisesRegex(ValueError, 'Provider'):
                feedback_record(store, 'b1', None)
            with self.assertRaisesRegex(ValueError, 'Every source'):
                feedback_record(store, 'b1', 'explicit_training_permission')
            topic['evidence'][0].update(training_eligible=True, rights_evidence='project-owned fixture')
            store.put_topic(topic)
            store.review('topic', 't1', 'approved')
            with self.assertRaises(ValueError):
                feedback_record(store, 'b1', 'explicit_training_permission')
            brief = store.briefing('b1')
            brief['topic_revisions'] = {'t1': digest(topic['evidence'])}
            store.save_briefing(brief)
            store.review('briefing', 'b1', 'approved', stage='script')
            record = feedback_record(store, 'b1', 'explicit_training_permission')
            self.assertTrue(record['training_eligible'])
            self.assertEqual(record['evidence'], topic['evidence'])
            self.assertEqual(record['provenance']['teacher_request_id'], 'test-request')


if __name__ == '__main__':
    unittest.main()
