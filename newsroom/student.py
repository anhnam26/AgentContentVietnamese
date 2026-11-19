"""Immutable custom 110M base and checksum-verified last-block learning adapters."""
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
EXPORT = ROOT / 'runs/hf_model_eval/AgentContentVietnamese-110m'
MODEL_SHA = '461a96ffeae92f2a7fbcaa4e4fd786f42e04e27cc1a7ed33e9916664c58d6429'
SOURCE_SHA = 'b174f36a9f1ddba2c8e34d24227caeca5917be1bc2c09bd37bbe7978c662bac5'
PINNED = {'model.safetensors': MODEL_SHA,
          'tokenizer.model': '863945d0e4b656eee448fe84fc622e416677a378c6ab88e2153edd7611ab0355',
          'config.json': 'a61edf52416b017bde3384c95cefaab3b95ee548c2601036512a82a1b0efdc44'}

# Wait for whitespace after number + period so a decimal can finish decoding.
SENTENCE_END = re.compile(r'(?:[!?]+|\u2026|\.{2,}|(?<!\d)\.|\.(?=\s))["\'\u201d\u2019)]*(?=\s|$)')


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def load_student(device='cpu'):
    """Verify manifest payload and pinned reviewed model source before loading tensors."""
    manifest = json.loads((EXPORT / 'export-manifest.json').read_text(encoding='utf-8'))
    entries = {entry['path']: entry for entry in manifest['files']}
    for name in ('model.safetensors', 'tokenizer.model', 'config.json'):
        entry = entries[name]
        path = EXPORT / name
        if entry['sha256'] != PINNED[name] or sha256(path) != entry['sha256'] or path.stat().st_size != entry['bytes']:
            raise RuntimeError(f'Student checksum mismatch: {name}')
    if entries['model.safetensors']['sha256'] != MODEL_SHA:
        raise RuntimeError('Student is not the pinned pretrain export')
    if sha256(ROOT / 'scripts/pretrain_model.py') != SOURCE_SHA:
        raise RuntimeError('Reviewed model implementation changed')
    import sentencepiece as spm
    from safetensors.torch import load_file
    from scripts.pretrain_model import CausalLM
    tokenizer = spm.SentencePieceProcessor(model_file=str(EXPORT / 'tokenizer.model'))
    config = json.loads((EXPORT / 'config.json').read_text(encoding='utf-8'))
    if tokenizer.vocab_size() != config['vocab_size']:
        raise RuntimeError('Tokenizer/model vocabulary mismatch')
    model = CausalLM(config)
    model.load_state_dict(load_file(str(EXPORT / 'model.safetensors')), strict=True)
    return model.to(device).eval(), tokenizer


def load_adapter(model, adapter, root=ROOT):
    """Accept only the full final-block tensor set tied to the immutable base."""
    from safetensors.torch import load_file
    root = Path(root).resolve()
    path = (root / adapter['path']).resolve()
    if not path.is_relative_to(root) or adapter.get('base_model_sha256') != MODEL_SHA:
        raise RuntimeError('Adapter path or base checksum mismatch')
    if sha256(path) != adapter.get('sha256'):
        raise RuntimeError('Adapter checksum mismatch')
    tensors = load_file(str(path), device=str(next(model.parameters()).device))
    prefix = f'blocks.{len(model.blocks) - 1}.'
    expected = {k: v for k, v in model.state_dict().items() if k.startswith(prefix)}
    if set(tensors) != set(expected) or any(tensors[k].shape != expected[k].shape for k in expected):
        raise RuntimeError('Adapter tensor set or shape mismatch')
    import torch
    if not all(torch.isfinite(t).all() for t in tensors.values()):
        raise RuntimeError('Nonfinite adapter weights')
    model.load_state_dict(tensors, strict=False)
    return model.eval()


def generate_completion(model, tokenizer, prompt, max_new_tokens, *, stop_on_repetition=False,
                        stop_at_sentence=False, temperature=0.0, keep_partial=False):
    import torch
    from torch.nn import functional as F
    device = next(model.parameters()).device
    tokens = tokenizer.encode(prompt, out_type=int)
    tokens = tokens[-min(768, model.config['context_length'] - max_new_tokens):]
    if not tokens:
        raise ValueError('Prompt has no tokens or context is exhausted')
    generated = []
    ended_with_eos = False
    with torch.inference_mode():
        for _ in range(max_new_tokens):
            hidden = model.hidden(torch.tensor([tokens + generated], device=device))[:, -1]
            logits = F.linear(hidden, model.embedding.weight)[0]
            logits[[i for i in (tokenizer.pad_id(), tokenizer.bos_id(), tokenizer.unk_id()) if i >= 0]] = -torch.inf
            if keep_partial and not tokenizer.decode(generated).strip():
                logits[tokenizer.eos_id()] = -torch.inf
            if temperature > 0:
                scores, choices = logits.topk(min(8, logits.numel()))
                probabilities = (scores.float() / temperature).softmax(dim=0)
                token = int(choices[torch.multinomial(probabilities, 1).item()])
            else:
                token = int(logits.argmax())
            if token == tokenizer.eos_id():
                ended_with_eos = True
                break
            generated.append(token)
            if stop_at_sentence:
                text = tokenizer.decode(generated)
                boundary = SENTENCE_END.search(text)
                if boundary:
                    return text[:boundary.end()].rstrip()
            if stop_on_repetition:
                # Catch adjacent repetitions even when the model never emits EOS.
                for size in range(4, len(generated) // 2 + 1):
                    if generated[-2 * size:-size] == generated[-size:]:
                        if stop_at_sentence and not keep_partial:
                            return ''
                        return tokenizer.decode(generated[:-size]).rstrip()
    text = tokenizer.decode(generated)
    if stop_at_sentence:
        boundary = SENTENCE_END.search(text + ' ') if ended_with_eos else None
        if boundary:
            return text[:boundary.end()].rstrip()
        if not keep_partial:
            return ''
    return text
