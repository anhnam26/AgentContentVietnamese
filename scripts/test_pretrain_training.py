import copy
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import torch
from torch.nn import functional as F

from pretrain_checkpoint import (CheckpointManager, IncompatibleCheckpoint, capture_rng,
                                 restore_rng, run_lock)
from pretrain_model import CausalLM
from pretrain_training import (EpochBatches, TokenSchedule, evaluate, make_loader,
                               make_optimizer, seed_all, train_update)
from train_pretrain import StopRequest, checkpoint_state


def tiny_config():
    config = json.loads((Path(__file__).resolve().parents[1] / 'configs/pretrain_110m.json').read_text())
    config['model'].update(vocab_size=32, num_layers=2, hidden_size=16, num_heads=2,
                           intermediate_size=32, context_length=8)
    config['training'].update(precision='fp32', micro_batch_size=1,
                              gradient_accumulation_steps=2, loss_chunk_size=3, warmup_steps=2)
    return config


class TinyDataset:
    def __init__(self, size=11):
        self.size = size

    def __len__(self):
        return self.size

    def __getitem__(self, index):
        stream = (torch.arange(9) + index) % 28 + 4
        targets = stream[1:].clone()
        if index % 2:
            targets[-3:] = -100
        return dict(input_ids=stream[:-1], targets=targets)


class TrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        torch.set_num_threads(1)

    def setUp(self):
        seed_all(123)
        self.config = tiny_config()
        self.device = torch.device('cpu')

    def components(self):
        model = CausalLM(self.config['model'])
        optimizer = make_optimizer(model, self.config['training'], self.device)
        return model, optimizer, TokenSchedule(optimizer, self.config['training'], 10)

    def test_parameter_count_and_causality(self):
        model, _, _ = self.components()
        m = self.config['model']
        d, f, layers = m['hidden_size'], m['intermediate_size'], m['num_layers']
        self.assertEqual(sum(p.numel() for p in model.parameters()), m['vocab_size'] * d + layers * (4*d*d + 3*d*f + 2*d) + d)
        model.eval()
        x = TinyDataset()[0]['input_ids'].unsqueeze(0)
        changed = x.clone()
        changed[:, 4:] = 1
        torch.testing.assert_close(model(x)[:, :4], model(changed)[:, :4], rtol=0, atol=0)
        self.assertEqual(model(x).shape, (1, 8, 32))
        with self.assertRaises(ValueError):
            model(torch.zeros(1, 9, dtype=torch.long))

    def test_chunked_loss_and_gradients_match_full_head(self):
        model, _, _ = self.components()
        other = copy.deepcopy(model)
        item = TinyDataset()[1]
        x, y = item['input_ids'][None], item['targets'][None]
        loss = model.loss_sum(x, y, 3)
        reference = F.cross_entropy(other(x).reshape(-1, 32), y.reshape(-1), ignore_index=-100, reduction='sum')
        torch.testing.assert_close(loss, reference)
        loss.backward()
        reference.backward()
        for a, b in zip(model.parameters(), other.parameters()):
            torch.testing.assert_close(a.grad, b.grad, rtol=1e-4, atol=1e-6)

    def test_accumulation_matches_batch_with_padding_and_partial_update(self):
        a, opt_a, sched_a = self.components()
        b = copy.deepcopy(a)
        cfg = dict(self.config['training'], micro_batch_size=2, gradient_accumulation_steps=1)
        opt_b = make_optimizer(b, cfg, self.device)
        sched_b = TokenSchedule(opt_b, cfg, 10)
        data = TinyDataset(3)
        ia = iter(make_loader(data, self.config['training'], 0, 0, 0, self.device))
        ib = iter(make_loader(data, cfg, 0, 0, 0, self.device))
        for expected_samples in (2, 1):
            ra = train_update(a, opt_a, sched_a, ia, self.config['training'], self.device)
            rb = train_update(b, opt_b, sched_b, ib, cfg, self.device)
            self.assertEqual(ra['samples'], expected_samples)
            self.assertAlmostEqual(ra['loss'], rb['loss'], places=5)
            for pa, pb in zip(a.parameters(), b.parameters()):
                torch.testing.assert_close(pa, pb, rtol=1e-4, atol=1e-6)

    def test_sampler_cursor_is_independent_of_prefetch(self):
        sampler = EpochBatches(19, 3, 123, 0)
        prefetched = list(sampler)
        self.assertEqual(sampler.cursor, 0)
        self.assertEqual(list(EpochBatches(19, 3, 123, 0, 6)), prefetched[2:])
        self.assertEqual(sorted(sum(prefetched, [])), list(range(19)))

    def test_stop_request_during_accumulation_finishes_update(self):
        model, optimizer, scheduler = self.components()
        with tempfile.TemporaryDirectory() as tmp:
            stop = StopRequest(Path(tmp) / 'STOP')
            def request(micro):
                if micro == 0:
                    stop.handle(None, None)
            iterator = iter(make_loader(TinyDataset(), self.config['training'], 0, 0, 0, self.device))
            result = train_update(model, optimizer, scheduler, iterator, self.config['training'], self.device, request)
            self.assertTrue(stop.requested)
            self.assertEqual(result['samples'], 2)
            self.assertEqual(scheduler.completed_steps, 1)
