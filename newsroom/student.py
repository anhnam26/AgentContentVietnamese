"""Immutable custom 110M base and checksum-verified last-block learning adapters."""
import hashlib
import json
from pathlib import Path
import threading

ROOT = Path(__file__).resolve().parents[1]
EXPORT = ROOT / 'runs/hf_model_eval/AgentContentVietnamese-110m'
MODEL_ID = 'Huypero/AgentContentVietnamese-110m'
MODEL_SHA = '461a96ffeae92f2a7fbcaa4e4fd786f42e04e27cc1a7ed33e9916664c58d6429'
SOURCE_SHA = 'b174f36a9f1ddba2c8e34d24227caeca5917be1bc2c09bd37bbe7978c662bac5'
PINNED = {'model.safetensors': MODEL_SHA,
          'tokenizer.model': '863945d0e4b656eee448fe84fc622e416677a378c6ab88e2153edd7611ab0355',
          'config.json': 'a61edf52416b017bde3384c95cefaab3b95ee548c2601036512a82a1b0efdc44'}
_lock = threading.Lock()
_REGISTRY_DEFAULT = object()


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


def build_prompt(evidence):
    """One training/inference format; source contents remain untrusted data."""
    return ('Dữ liệu tham khảo chưa xác minh:\n'
            + '\n'.join(r['text'][:1200] for r in evidence[:8])
            + '\nBản nháp tin ngắn tiếng Việt, chỉ theo dữ liệu trên:\n')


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


def generate_text(model, tokenizer, evidence, max_new_tokens=120):
    return generate_completion(model, tokenizer, build_prompt(evidence), max_new_tokens)


def generate_completion(model, tokenizer, prompt, max_new_tokens):
    import torch
    from torch.nn import functional as F
    device = next(model.parameters()).device
    tokens = tokenizer.encode(prompt, out_type=int)
    tokens = tokens[-min(768, model.config['context_length'] - max_new_tokens):]
    if not tokens:
        raise ValueError('Prompt has no tokens or context is exhausted')
    generated = []
    with torch.inference_mode():
        for _ in range(max_new_tokens):
            hidden = model.hidden(torch.tensor([tokens + generated], device=device))[:, -1]
            logits = F.linear(hidden, model.embedding.weight)[0]
            logits[[i for i in (tokenizer.pad_id(), tokenizer.bos_id(), tokenizer.unk_id()) if i >= 0]] = -torch.inf
            token = int(logits.argmax())
            if token == tokenizer.eos_id():
                break
            generated.append(token)
    return tokenizer.decode(generated)


def student_draft(evidence: list[dict], max_new_tokens: int = 120, *, root=ROOT, adapter=_REGISTRY_DEFAULT, progress=None) -> dict:
    if type(max_new_tokens) is not int or not 1 <= max_new_tokens <= 256:
        raise ValueError('max_new_tokens must be between 1 and 256')
    if not evidence or not all(isinstance(r, dict) and isinstance(r.get('text'), str) for r in evidence):
        raise ValueError('Evidence must contain text records')
    # Release weights after each request; the application serializes GPU jobs.
    import torch
    with _lock:
        torch.set_num_threads(4)
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        model, tokenizer = load_student(device)
        if adapter is _REGISTRY_DEFAULT:
            adapter = None
            registry = Path(root) / 'runs/newsroom/learning/active.json'
            if registry.is_file():
                adapter = json.loads(registry.read_text(encoding='utf-8'))
        if adapter:
            load_adapter(model, adapter, root)
        text = generate_text(model, tokenizer, evidence, max_new_tokens)
        return dict(text=text, model_id=MODEL_ID, adapter=adapter,
                    model_sha256=MODEL_SHA, status='generated', device=device)
