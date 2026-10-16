import unittest
from scripts.newsroom_benchmark import heuristic_checks, repeated_4grams


class BenchmarkTests(unittest.TestCase):
    def test_repetition(self):
        self.assertEqual(repeated_4grams('a b c d a b c d'), 1)
        self.assertEqual(repeated_4grams('a b c'), 0)

    def test_numeric_and_abstention(self):
        row = {'category': 'numbers', 'prompt': 'Có bao nhiêu người đăng ký? Dữ liệu: Có 12 người đăng ký.'}
        self.assertTrue(heuristic_checks(row, '12')['numeric_exact'])
        self.assertFalse(heuristic_checks(row, 'Có 14')['numeric_exact'])
        self.assertTrue(heuristic_checks({'category': 'abstention', 'prompt': ''}, 'Chưa có thông tin.')['abstention_phrase'])

    def test_format_is_only_heuristic(self):
        row = {'category': 'format', 'prompt': 'Trả lời JSON với đúng hai khóa dia_diem và so_nguoi.'}
        self.assertTrue(heuristic_checks(row, '{"dia_diem":"A","so_nguoi":12}')['json_exact_keys'])
        self.assertFalse(heuristic_checks(row, '{"other":12}')['json_exact_keys'])


if __name__ == '__main__':
    unittest.main()
