import tempfile
import unittest
from pathlib import Path

from newsroom import learning
from newsroom.settings import Settings
from newsroom.store import Store, digest


class LearningTests(unittest.TestCase):
    def test_explicit_base_selection_ignores_stale_filesystem_registry(self):
        import json
        from unittest.mock import patch
        from newsroom.student import student_draft
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / 'runs/newsroom/learning/active.json'
            registry.parent.mkdir(parents=True)
            registry.write_text(json.dumps({'path': 'missing.safetensors'}))
            with patch('newsroom.student.load_student', return_value=(object(), object())), \
                 patch('newsroom.student.generate_text', return_value='Bản viết thử'):
                result = student_draft([{'text': 'Nguồn'}], root=directory, adapter=None)
            self.assertEqual(result['text'], 'Bản viết thử')
            self.assertIsNone(result['adapter'])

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
            evidence[0]['license'] = 'unverified'
            store.put_topic({'id': 't1', 'query': 'Library', 'evidence': evidence})
            rejected = learning.observe_feedback(settings, store, 'b1')
            self.assertIn('source_training_rights_missing:e1', rejected['reasons'])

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


class PersistentSplitTests(unittest.TestCase):
    def record(self, name, topic, **source):
        return {'id': name, 'group_id': name, 'provenance': {'topic_ids': [topic]},
                'evidence': [dict(id=name, text=name, **source)]}

    def test_second_batch_preserves_train_and_evaluation_roles_across_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'test.sqlite3')
            learning._init(store)
            first = [self.record('a', 'topic-a', article_id='article-a'),
                     self.record('b', 'topic-b', payload_sha256='hash-b')]
            train, held = learning._persistent_split(store, first)
            self.assertEqual((len(train), len(held)), (1, 1))
            trained = train[0]
            evaluated = held[0]
            second = [self.record('new-train', trained['provenance']['topic_ids'][0]),
                      self.record('new-eval', 'alias', **{k: v for k, v in evaluated['evidence'][0].items()
                                                       if k in ('article_id', 'payload_sha256')})]
            new_train, new_held = learning._persistent_split(store, second)
            self.assertEqual([r['id'] for r in new_train], ['new-train'])
            self.assertEqual([r['id'] for r in new_held], ['new-eval'])

    def test_overlapping_source_aliases_are_one_independent_group(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'test.sqlite3')
            learning._init(store)
            records = [self.record('a', 'topic-a', article_id='article'),
                       self.record('b', 'topic-b', article_id='article', payload_sha256='hash'),
                       self.record('c', 'topic-c', payload_sha256='hash')]
            self.assertEqual(learning._persistent_split(store, records), ([], []))

    def test_bridge_between_historical_train_and_eval_is_quarantined(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'test.sqlite3')
            learning._init(store)
            train, held = learning._persistent_split(store, [self.record('a', 'a'), self.record('b', 'b')])
            bridge = self.record('bridge', train[0]['provenance']['topic_ids'][0])
            bridge['provenance']['topic_ids'] += held[0]['provenance']['topic_ids']
            self.assertEqual(learning._persistent_split(store, [bridge]), ([], []))

    def test_single_event_returns_informative_status_without_loading_model(self):
        from newsroom.store import encoded
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(root=Path(directory))
            store = Store(settings.database)
            learning._init(store)
            store.set_config('learning', {'minimum_examples': 2})
            for name in ('a', 'b'):
                record = self.record(name, 'same-topic')
                store.execute('INSERT INTO learning_examples VALUES(?,?,?,?,?,?,?)',
                              (name, name, encoded(record), 1, '[]', None, '2026-10-20'))
            result = learning.run_learning(settings, store)
            self.assertEqual(result['status'], 'insufficient_independent_data')
            self.assertEqual(learning.learning_status(settings, store)['trained_examples'], 0)

    def test_legacy_evaluation_role_is_never_assigned_to_training(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'test.sqlite3')
            learning._init(store)
            old_held = self.record('old-held', 'old-event', payload_sha256='shared-hash')
            alias = self.record('alias', 'new-topic', payload_sha256='shared-hash')
            fresh = self.record('fresh', 'fresh-topic')
            train, held = learning._persistent_split(store, [alias, fresh], [old_held])
            self.assertEqual([r['id'] for r in train], ['fresh'])
            self.assertEqual([r['id'] for r in held], ['alias'])

    def test_registry_failure_rolls_back_database_activation(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(root=Path(directory))
            store = Store(settings.database)
            old = {'path': 'old.safetensors'}
            store.set_config('active_student_checkpoint', old)
            registry = settings.output / 'learning/active.json'
            registry.parent.mkdir(parents=True)
            registry.write_text('old-registry', encoding='utf-8')
            with patch.object(Path, 'replace', side_effect=OSError('registry unavailable')):
                with self.assertRaisesRegex(OSError, 'registry unavailable'):
                    learning._activate_checkpoint(settings, store, {'path': 'new.safetensors'})
            self.assertEqual(store.config('active_student_checkpoint'), old)
            self.assertEqual(registry.read_text(encoding='utf-8'), 'old-registry')
            self.assertFalse(registry.with_suffix('.tmp').exists())


if __name__ == '__main__':
    unittest.main()
