"""Single-GPU pretraining with automatic, exact-cursor checkpoint resume."""
import argparse
import json
import math
from pathlib import Path
import platform
import signal
import time

import torch

from pretrain_checkpoint import (CheckpointManager, atomic_json, capture_rng, file_sha,
                                 restore_rng, run_lock)
from pretrain_dataset import CausalTokenDataset
from pretrain_model import CausalLM
from pretrain_training import (TokenSchedule, evaluate, make_loader, make_optimizer,
                               seed_all, train_update)

ROOT = Path(__file__).resolve().parents[1]


class StopRequest:
    def __init__(self, stop_file):
        self.stop_file = Path(stop_file)
        self.signaled = False
        self.handlers = {}

    @property
    def requested(self):
        return self.signaled or self.stop_file.exists()

    def handle(self, signum, frame):
        self.signaled = True
        print('\nStop requested: finish current optimizer step, save checkpoint, then exit. Please wait.', flush=True)

    def __enter__(self):
        for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
            sig = getattr(signal, name, None)
            if sig is not None:
                self.handlers[sig] = signal.signal(sig, self.handle)
        return self

    def __exit__(self, *args):
        for sig, handler in self.handlers.items():
            signal.signal(sig, handler)


def validate_config(config):
    m, t = config['model'], config['training']
    for name in ('vocab_size', 'num_layers', 'hidden_size', 'num_heads', 'intermediate_size', 'context_length'):
        if type(m[name]) is not int or m[name] < 1:
            raise ValueError(f'Invalid model {name}')
    if m['rms_norm_eps'] <= 0 or m['rope_theta'] <= 0:
        raise ValueError('Invalid normalization/RoPE settings')
    for name in ('epochs', 'micro_batch_size', 'gradient_accumulation_steps', 'loss_chunk_size'):
        if type(t[name]) is not int or t[name] < 1:
            raise ValueError(f'Invalid training {name}')
    if t['precision'] not in ('bf16', 'fp32') or t['warmup_steps'] < 0:
        raise ValueError('Only bf16/fp32 and nonnegative warmup are supported')
    if not 0 < t['min_learning_rate'] <= t['learning_rate']:
        raise ValueError('Invalid learning rate range')
    if len(t['betas']) != 2 or any(not 0 <= b < 1 for b in t['betas']):
        raise ValueError('Invalid AdamW betas')
    if t['epsilon'] <= 0 or t['max_grad_norm'] <= 0 or t['weight_decay'] < 0:
        raise ValueError('Invalid optimizer settings')
    for group, names in [('checkpoint', ('every_steps', 'every_minutes', 'keep_last')),
                         ('evaluation', ('quick_every_steps', 'quick_sequences', 'full_every_steps')),
                         ('logging', ('every_steps',))]:
        if any(config[group][name] <= 0 for name in names):
            raise ValueError(f'Invalid {group} settings')


def data_identity(root, config):
    path = root / 'binary/manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if not manifest.get('complete'):
        raise RuntimeError('Dataset is not complete')
    tokenizer = manifest['tokenizer']
    if config['model']['context_length'] != manifest['context_length']:
        raise ValueError('Model context must match the existing dataset; do not edit its manifest')
    if config['model']['vocab_size'] != tokenizer['actual_vocab']:
        raise ValueError('Model vocabulary does not match tokenizer')
    actual = file_sha(root / tokenizer['model'])
    if actual != tokenizer['sha256']:
        raise RuntimeError('Tokenizer checksum mismatch')
    for shard in manifest['shards']:
        import numpy as np
        expected = (shard['sequences'] * manifest['context_length'] + 1) * np.dtype(shard['dtype']).itemsize
        if (root / shard['file']).stat().st_size != expected:
            raise RuntimeError(f'Binary length mismatch: {shard["file"]}')
    return dict(manifest_sha256=file_sha(path), tokenizer_sha256=actual)


def make_contract(config, identity, total_steps, device):
    folder = Path(__file__).resolve().parent
    sources = ['pretrain_model.py', 'pretrain_training.py', 'pretrain_checkpoint.py',
               'pretrain_dataset.py', 'train_pretrain.py']
    return dict(config=config, data=identity, total_steps=total_steps,
                source_sha256={name: file_sha(folder / name) for name in sources},
                runtime=dict(torch=str(torch.__version__), cuda=torch.version.cuda,
                             python=platform.python_version(), device=device.type))


def checkpoint_state(model, optimizer, scheduler, progress, contract):
    return dict(format_version=1, contract=contract, model=model.state_dict(),
                optimizer=optimizer.state_dict(), scheduler=scheduler.state_dict(),
                progress=dict(progress), rng=capture_rng())


def write_log(run, event, **values):
    row = dict(time=time.time(), event=event, **values)
    line = json.dumps(row, ensure_ascii=False, allow_nan=False)
    with (run / 'metrics.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(line + '\n')
    print(line, flush=True)
