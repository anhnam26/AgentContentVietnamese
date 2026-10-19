import tempfile
import unittest
from pathlib import Path

from newsroom import learning
from newsroom.settings import Settings
from newsroom.store import Store, digest


class LearningTests(unittest.TestCase):
    def test_restart_recovery_releases_interrupted_learning_without_claiming_training(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(root=Path(directory))
            store = Store(settings.database)
            learning.learning_status(settings, store)
            store.execute('INSERT INTO learning_runs VALUES(?,?,?,?)',
                          ('run1', 'running', '{"id":"run1","status":"running"}', '2026-10-20'))
            learning.recover_learning(settings, store)
            status = learning.learning_status(settings, store)
            self.assertEqual(status['last_run']['status'], 'interrupted')
            self.assertEqual(status['trained_examples'], 0)

    def test_verified_feedback_needs_no_human_review_and_changed_sources_invalidate_it(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(root=Path(directory))
            store = Store(settings.database)
            evidence = [{'id': 'e1', 'text': 'Có 12 người đăng ký tại thư viện.',
                         'training_eligible': True, 'license': 'test-fixture-original',
                         'rights_evidence': 'Self-authored test fixture'}]
            store.put_topic({'id': 't1', 'query': 'Thư viện', 'evidence': evidence})
            script = {'items': [{'narration': evidence[0]['text']}]}
            brief = {'id': 'b1', 'script': script, 'student_draft': {'text': 'Có 999 người.'},
                     'teacher_review': {'status': 'completed', 'request_id': 'r1', 'model': 'fixture',
                                        'training_terms': {'permission': 'explicit_training_permission',
                                                           'reference': 'test fixture permission',
                                                           'model': 'fixture', 'verified_at': '2026-10-20'},
                                        'proposed_script': script, 'proposal_quality': {'passed': True}},
                     'quality': {'passed': True}, 'topic_revisions': {'t1': digest(evidence)}}
            store.save_briefing(brief, 'draft')
            result = learning.observe_feedback(settings, store, 'b1')
            self.assertTrue(result['eligible'], result)
            self.assertEqual(learning.learning_status(settings, store)['eligible_examples'], 1)
            evidence[0]['text'] = 'Có 14 người đăng ký tại thư viện.'
            store.put_topic({'id': 't1', 'query': 'Thư viện', 'evidence': evidence})
            result = learning.observe_feedback(settings, store, 'b1')
            self.assertFalse(result['eligible'])
            self.assertIn('source_revision_changed', result['reasons'])
            self.assertEqual(learning.learning_status(settings, store)['eligible_examples'], 0)

    def test_missing_rights_are_durable_and_never_count_as_training(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(root=Path(directory))
            store = Store(settings.database)
            evidence = [{'id': 'e1', 'text': 'Thư viện mở cửa sáng thứ bảy.'}]
            store.put_topic({'id': 't1', 'query': 'Thư viện', 'evidence': evidence})
            store.save_briefing({'id': 'b1', 'script': {'items': [{'narration': evidence[0]['text']}]},
                                 'student_draft': {'text': ''},
                                 'teacher_review': {'status': 'completed', 'request_id': 'r1'},
                                 'quality': {'passed': True}, 'topic_revisions': {'t1': digest(evidence)}}, 'draft')
            first = learning.observe_feedback(settings, store, 'b1')
            self.assertFalse(first['eligible'])
            self.assertIn('provider_training_permission_missing', first['reasons'])
            learning.observe_feedback(settings, store, 'b1')
            status = learning.learning_status(settings, store)
            self.assertEqual(status['examples_total'], 1)
            self.assertEqual(status['trained_examples'], 0)
            result = learning.run_learning(settings, store)
            self.assertEqual(result['status'], 'insufficient_eligible_data')
            self.assertEqual(learning.learning_status(settings, store)['trained_examples'], 0)

    def test_generation_gate_rejects_empty_or_invented_numbers(self):
        row = {'evidence': [{'text': 'Có 12 người đăng ký tại thư viện.'}],
               'revised': 'Có 12 người đăng ký tại thư viện.'}
        self.assertFalse(learning.generation_check('', row)['passed'])
        self.assertFalse(learning.generation_check('Có 999 người đăng ký tại thư viện.', row)['passed'])
        self.assertTrue(learning.generation_check('Có 12 người đăng ký tại thư viện.', row)['passed'])


if __name__ == '__main__':
    unittest.main()
