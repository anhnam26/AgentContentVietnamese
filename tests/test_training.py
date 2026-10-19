import copy
import unittest

from newsroom.training import synthetic_records, split_records, encode_record, eligible, tune, benchmark_records
from scripts.pretrain_model import CausalLM
import torch
from pathlib import Path
import tempfile
from newsroom import student


class Tokenizer:
    def encode(self, text, out_type=int):
        return [4 + ord(c) % 20 for c in text]
    def eos_id(self):
        return 2


class TrainingTests(unittest.TestCase):
    def test_feedback_encoder_uses_inference_prompt_and_keeps_eos(self):
        row = synthetic_records(1)[0]
        row['original'] = student.build_prompt(row['evidence'])
        x, y = encode_record(row, Tokenizer(), 96)
        self.assertEqual(int(y[-1]), 2)
        prompt = Tokenizer().encode(student.build_prompt(row['evidence']), out_type=int)
        self.assertEqual(x[:8].tolist(), prompt[-49:][:8])

    def test_bad_adapter_hash_does_not_change_weights(self):
        model = CausalLM(dict(vocab_size=24, hidden_size=16, num_heads=2, num_layers=1,
                             intermediate_size=32, context_length=96, rope_theta=10000.,
                             rms_norm_eps=1e-5, gradient_checkpointing=False))
        before = model.blocks[0].down.weight.detach().clone()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'adapter.safetensors'
            path.write_bytes(b'wrong bytes')
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                student.load_adapter(model, {'path': 'adapter.safetensors', 'sha256': '0' * 64,
                                            'base_model_sha256': student.MODEL_SHA}, directory)
        self.assertTrue(torch.equal(before, model.blocks[0].down.weight))
    def test_benchmark_distinct_unicode_and_disjoint(self):
        rows = benchmark_records()
        self.assertGreaterEqual(len(rows), 100)
        self.assertEqual(len(rows), len({r['prompt'] for r in rows}))
        self.assertIn('Dữ liệu', rows[0]['prompt'])
        self.assertFalse({r['prompt'] for r in rows} & {r['original'] for r in synthetic_records()})

    def test_rights_default_deny(self):
        row = synthetic_records(1)[0]
        self.assertTrue(eligible(row))
        for key in ('training_eligible', 'api_terms', 'source_rights', 'provenance', 'evidence', 'original', 'revised'):
            bad = copy.deepcopy(row)
            bad.pop(key)
            self.assertFalse(eligible(bad), key)

    def test_mask_and_shift(self):
        row = synthetic_records(1)[0]
        x, y = encode_record(row, Tokenizer(), 96)
        self.assertEqual(x.shape, y.shape)
        self.assertTrue((y == -100).any())
        self.assertTrue((y != -100).any())
        valid = (y != -100).nonzero().flatten()
        self.assertTrue(torch.equal(y[valid[:-1]], x[valid[:-1] + 1]))

    def test_disjoint_reproducible(self):
        rows = synthetic_records(30)
        a, b = split_records(rows, 42)
        self.assertEqual(split_records(rows, 42), (a, b))
        self.assertFalse({r['group_id'] for r in a} & {r['group_id'] for r in b})
        with self.assertRaises(ValueError):
            split_records(rows + [rows[0]], 42)

    def test_cpu_update(self):
        torch.manual_seed(42)
        config = dict(vocab_size=24, hidden_size=16, num_heads=2, num_layers=1,
                      intermediate_size=32, context_length=96, rope_theta=10000.,
                      rms_norm_eps=1e-5, gradient_checkpointing=False)
        model = CausalLM(config)
        before = model.blocks[-1].down.weight.detach().clone()
        train, held = split_records(synthetic_records(10), 42)
        report = tune(model, Tokenizer(), train, held, epochs=1, context=96)
        self.assertEqual(report['completed_epochs'], 1)
        self.assertTrue(torch.isfinite(torch.tensor(report['heldout_after'])))
        self.assertFalse(torch.equal(before, model.blocks[-1].down.weight))


if __name__ == '__main__':
    unittest.main()
