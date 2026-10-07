"""Small tests for evaluation integrity helpers; no model download needed."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from evaluate_hf_model import PROMPTS, repetition_fraction, verify_files, write_samples


class EvaluationHelpersTests(unittest.TestCase):
    def test_hash_and_size_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'weights').write_bytes(b'abc')
            entry = dict(path='weights', bytes=3, sha256=hashlib.sha256(b'abc').hexdigest())
            self.assertEqual(verify_files(root, [entry]), ['weights'])
            (root / 'weights').write_bytes(b'abd')
            with self.assertRaisesRegex(RuntimeError, 'Checksum'):
                verify_files(root, [entry])
            (root / 'weights').write_bytes(b'abcd')
            with self.assertRaisesRegex(RuntimeError, 'size'):
                verify_files(root, [entry])

    def test_manifest_cannot_escape_root(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'escapes'):
                verify_files(Path(directory), [dict(path='../outside', sha256='')])

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                verify_files(Path(directory), [dict(path='absent', sha256='')])

    def test_repetition_fraction(self):
        self.assertEqual(repetition_fraction([]), 0)
        self.assertEqual(repetition_fraction([1, 2, 3]), 0)
        self.assertEqual(repetition_fraction([1, 2, 3, 4, 5]), 0)
        self.assertAlmostEqual(repetition_fraction([1] * 7), 0.75)
        with self.assertRaises(ValueError):
            repetition_fraction([1], 0)

    def test_prompt_suite(self):
        self.assertEqual(len(PROMPTS), 20)
        self.assertEqual(sum(p[0] == 'instruction' for p in PROMPTS), 6)
        self.assertEqual(len({p[1] for p in PROMPTS}), 20)

    def test_report_preserves_vietnamese(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'samples.md'
            item = dict(category='continuation', name='example', mode='greedy',
                        prompt='Tiếng Việt', continuation=' có dấu.', generated_tokens=3,
                        stop_reason='eos', tokens_per_second=10.0, repeated_4gram_fraction=0.0)
            write_samples(path, [item])
            text = path.read_text(encoding='utf-8')
            self.assertIn('Tiếng Việt', text)
            self.assertIn(' có dấu.', text)


if __name__ == '__main__':
    unittest.main()