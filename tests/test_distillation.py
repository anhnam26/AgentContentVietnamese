import unittest

from newsroom.distillation import validate_teacher_target
from newsroom.rag import build_context, rank_evidence
from newsroom.training import eligible


class DistillationTests(unittest.TestCase):
    def setUp(self):
        self.evidence = [
            {'id': 'e1', 'title': 'Cong nghe', 'url': 'https://example.test/1',
             'text': 'C\u00f4ng ngh\u1ec7 xanh co 12 du an dang duoc trien khai tai Viet Nam.'},
            {'id': 'e2', 'title': 'Giao duc', 'url': 'https://example.test/2',
             'text': 'Mot truong hoc mo phong thi nghiem moi cho hoc sinh.'},
        ]

    def test_retriever_is_bounded_and_query_relevant(self):
        selected = rank_evidence('C\u00f4ng ngh\u1ec7', self.evidence, limit=1, max_chars=40)
        self.assertEqual([row['id'] for row in selected], ['e1'])
        self.assertLessEqual(len(selected[0]['text']), 40)

    def test_context_keeps_source_identity(self):
        context = build_context('cong nghe', self.evidence, limit=2, max_chars=500)
        self.assertEqual(context['query'], 'cong nghe')
        self.assertEqual({row['id'] for row in context['evidence']}, {'e1', 'e2'})

    def test_teacher_target_rejects_new_numbers(self):
        with self.assertRaises(ValueError):
            validate_teacher_target('Cong nghe xanh co 99 du an dang duoc trien khai tai Viet Nam.',
                                    self.evidence)

    def test_user_authorized_distillation_is_an_explicit_training_mode(self):
        row = {'training_eligible': True, 'api_terms': 'user_authorized_local_distillation',
               'source_rights': 'explicit_training_permission', 'original': 'x', 'revised': 'y',
               'evidence': [{}], 'provenance': {'origin': 'test'}, 'group_id': 'g'}
        self.assertTrue(eligible(row))

    def test_user_authorized_source_mode_is_trainable_without_rights_metadata(self):
        row = {'training_eligible': True, 'api_terms': 'user_authorized_local_distillation',
               'source_rights': 'user_authorized_local_distillation', 'original': 'x', 'revised': 'y',
               'evidence': [{}], 'provenance': {'origin': 'test'}, 'group_id': 'g'}
        self.assertTrue(eligible(row))


if __name__ == '__main__':
    unittest.main()
