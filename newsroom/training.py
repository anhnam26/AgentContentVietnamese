"""Rights-gated supervised tuning with completed-epoch checkpoints."""
import json
from pathlib import Path
import random
import time
import torch


def eligible(row):
    return (row.get('training_eligible') is True
            and row.get('api_terms') == 'user_authorized_local_distillation'
            and row.get('source_rights') == 'user_authorized_local_distillation'
            and all(row.get(k) for k in ('id', 'original', 'prompt', 'revised', 'provenance')))


def encode_record(row, tokenizer, context):
    if not eligible(row) or context < 8:
        raise ValueError('Invalid training record or context')
    prompt = tokenizer.encode(row['prompt'], out_type=int)
    answer = tokenizer.encode(row['revised'], out_type=int) + [tokenizer.eos_id()]
    if not prompt or len(prompt) + len(answer) - 1 > context:
        raise ValueError('Prompt and teacher answer exceed the training context')
    ids = prompt + answer
    labels = [-100] * len(prompt) + answer
    return torch.tensor(ids[:-1]), torch.tensor(labels[1:])


def tune(model, tokenizer, train, epochs=2, context=128, lr=1e-4, output=None, seed=42, progress=None):
    if epochs < 1 or not train:
        raise ValueError('Require positive epochs and at least one example')
    if len({row['original'] for row in train}) != len(train):
        raise ValueError('Duplicate prompts across data')
    torch.manual_seed(seed)
    device = next(model.parameters()).device
    for parameter in model.parameters():
        parameter.requires_grad_(False)
    # Last transformer block only. Tied vocabulary embeddings remain immutable.
    for parameter in model.blocks[-1].parameters():
        parameter.requires_grad_(True)
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr)
    encoded = {id(r): tuple(t.to(device) for t in encode_record(r, tokenizer, context)) for r in train}
    def loss(row):
        x, y = encoded[id(row)]
        return model.loss_sum(x[None], y[None], chunk_size=64) / (y != -100).sum()

    report = dict(scope='last_transformer_block_only', seed=seed, device=str(device),
                  train_count=len(train), heldout_count=0, context=context, learning_rate=lr,
                  batch_size=1, completed_epochs=0, epochs=[],
                  trainable_parameters=sum(p.numel() for p in model.parameters() if p.requires_grad),
                  train_ids=[r['id'] for r in train])
    started = time.time()
    for epoch in range(epochs):
        model.train()
        order = list(train)
        random.Random(seed + epoch).shuffle(order)
        values = []
        for row in order:
            optimizer.zero_grad(set_to_none=True)
            value = loss(row)
            if not torch.isfinite(value):
                raise RuntimeError('Nonfinite training loss')
            value.backward()
            torch.nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad], 1.)
            optimizer.step()
            values.append(float(value.detach()))
        report['completed_epochs'] = epoch + 1
        report['epochs'].append(dict(epoch=epoch + 1, train_loss=sum(values) / len(values)))
        report['seconds'] = time.time() - started
        if output:
            from safetensors.torch import save_file
            from newsroom.student import MODEL_SHA, sha256
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            tensors = {name: p.detach().cpu().contiguous() for name, p in model.named_parameters() if p.requires_grad}
            save_file(tensors, str(directory / 'last.safetensors'))
            report['base_model_sha256'] = MODEL_SHA
            report['artifacts'] = {'last.safetensors': sha256(directory / 'last.safetensors')}
            (directory / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report['epochs'][-1]), flush=True)
        if progress:
            progress(f'Hoàn tất epoch {epoch + 1}/{epochs}', 10 + int(70 * (epoch + 1) / epochs))
    return report
