"""Evaluate a downloaded custom safetensors export using reviewed local code.

No download, training, or execution of remote Python code is performed here.
Validation targets from CausalTokenDataset are already shifted.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import time
import unicodedata

import numpy as np
import safetensors
from safetensors.torch import load_file
import sentencepiece as spm
import torch
from torch.nn import functional as F

from generate_pretrain import generate
from pretrain_checkpoint import atomic_json, file_sha
from pretrain_dataset import CausalTokenDataset
from pretrain_model import CausalLM
from pretrain_training import attention_context, autocast_context, evaluate

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = [
    ('continuation', 'economy', 'Trong bối cảnh kinh tế đang phục hồi, các doanh nghiệp nhỏ và vừa cần'),
    ('continuation', 'education', 'Để nâng cao chất lượng giáo dục ở vùng nông thôn, nhà trường cần'),
    ('continuation', 'technology', 'Trí tuệ nhân tạo đang được ứng dụng trong nhiều lĩnh vực. Tại Việt Nam,'),
    ('continuation', 'environment', 'Ô nhiễm không khí tại các thành phố lớn là vấn đề đáng lo ngại. Theo các chuyên gia,'),
    ('continuation', 'health', 'Một lối sống lành mạnh bắt đầu từ những thói quen nhỏ như'),
    ('continuation', 'tourism', 'Đà Nẵng thu hút du khách không chỉ bởi những bãi biển đẹp mà còn bởi'),
    ('continuation', 'agriculture', 'Nông dân Đồng bằng sông Cửu Long đang tìm cách thích ứng với biến đổi khí hậu bằng'),
    ('continuation', 'sports', 'Sau trận đấu, huấn luyện viên cho biết đội bóng cần'),
    ('continuation', 'culture', 'Tết Nguyên đán là dịp để các thành viên trong gia đình'),
    ('continuation', 'science', 'Năng lượng mặt trời được xem là một giải pháp giúp'),
    ('continuation', 'traffic', 'Để giảm ùn tắc giao thông trong giờ cao điểm, thành phố dự kiến'),
    ('continuation', 'daily_life', 'Buổi sáng ở Hà Nội, những con phố bắt đầu nhộn nhịp khi'),
    ('continuation', 'content', 'Một cuốn sách hay có thể giúp người đọc'),
    ('continuation', 'narrative', 'Lan mở cửa sổ, nhìn những giọt mưa rơi trên mái hiên và nhớ lại'),
    ('instruction', 'marketing', 'Hãy viết một đoạn quảng cáo khoảng 80 từ cho quán cà phê mới, giọng văn thân thiện, không bịa thông tin về giá.\nTrả lời:'),
    ('instruction', 'summary', 'Tóm tắt đoạn sau trong một câu: Trường tiểu học Hoa Mai tổ chức ngày hội đọc sách vào thứ sáu. Học sinh mang sách đến trao đổi và tham gia kể chuyện.\nTóm tắt:'),
    ('instruction', 'arithmetic', 'Câu hỏi: 12 + 15 bằng bao nhiêu? Chỉ trả lời một số.\nTrả lời:'),
    ('instruction', 'factual', 'Câu hỏi: Thủ đô của Việt Nam là thành phố nào?\nTrả lời:'),
    ('instruction', 'format', 'Liệt kê đúng ba lợi ích của việc đọc sách. Mỗi lợi ích một dòng, đánh số 1, 2, 3.\nTrả lời:'),
    ('instruction', 'grounding', 'Chỉ dùng thông tin sau: Cửa hàng Sen mở cửa lúc 8 giờ và đóng cửa lúc 20 giờ. Câu hỏi: Cửa hàng Sen đóng cửa lúc mấy giờ?\nTrả lời:'),
]


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def verify_files(root, entries):
    root = Path(root).resolve()
    checked = []
    for entry in entries:
        path = (root / entry['path']).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Manifest path escapes root')
        if 'bytes' in entry and path.stat().st_size != entry['bytes']:
            raise RuntimeError(f'File size mismatch: {path}')
        if file_sha(path) != entry['sha256']:
            raise RuntimeError(f'Checksum mismatch: {path}')
        checked.append(entry['path'])
    return checked


def verify_export(directory):
    manifest = read_json(directory / 'export-manifest.json')
    checked = verify_files(directory, manifest['files'])
    # Use only the already-reviewed local implementation, and reject differences.
    for name in ('pretrain_model.py', 'pretrain_training.py',
                 'pretrain_checkpoint.py', 'generate_pretrain.py'):
        if (directory / 'scripts' / name).read_text(encoding='utf-8') != (ROOT / 'scripts' / name).read_text(encoding='utf-8'):
            raise RuntimeError(f'Export/local source mismatch: {name}')
    if file_sha(directory / 'tokenizer.model') != manifest['tokenizer_sha256']:
        raise RuntimeError('Tokenizer hash mismatch')
    return manifest, checked


def verify_validation(root, summary, config):
    manifest_path = root / 'binary/manifest.json'
    if file_sha(manifest_path) != summary['data_checksums']['manifest_sha256']:
        raise RuntimeError('Validation manifest differs from training data')
    manifest = read_json(manifest_path)
    if not manifest['complete'] or manifest['context_length'] != config['context_length']:
        raise RuntimeError('Incomplete or incompatible validation data')
    entries = []
    for shard in manifest['shards']:
        if shard['split'] != 'validation':
            continue
        if shard['tokenizer_sha256'] != summary['data_checksums']['tokenizer_sha256']:
            raise RuntimeError('Validation tokenizer mismatch')
        entries.extend([dict(path=shard['file'], sha256=shard['sha256']),
                        dict(path=shard['documents_file'], sha256=shard['documents_sha256'])])
    if not entries:
        raise RuntimeError('No validation shards')
    return verify_files(root, entries)


def repetition_fraction(tokens, n=4):
    """Fraction of token n-grams beyond their first occurrence; not a quality score."""
    if n < 1:
        raise ValueError('n must be positive')
    grams = [tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)]
    return 1 - len(set(grams)) / len(grams) if grams else 0.0


@torch.inference_mode()
def technical_checks(model, tokenizer, device, precision):
    samples = ['Tiếng Việt có dấu: Đắk Lắk, Nguyễn Ái Quốc, thành phố Hồ Chí Minh.',
               'Giá 1.234.567 đồng; ngày 07/10/2026; AI và Python.',
               'Xin chào 👋 — café, Ω, 日本語.']
    roundtrips = []
    for text in samples:
        text = unicodedata.normalize('NFC', text)
        ids = tokenizer.encode(text)
        decoded = tokenizer.decode(ids)
        if decoded != text or tokenizer.unk_id() in ids:
            raise RuntimeError(f'Tokenizer roundtrip failed: {text}')
        roundtrips.append(dict(text=text, tokens=len(ids), exact=True))
    ids = torch.tensor([tokenizer.encode('Hôm nay, Việt Nam')], dtype=torch.long)
    model.cpu()
    cpu_logits = F.linear(model.hidden(ids)[:, -1], model.embedding.weight).float()
    if not bool(torch.isfinite(cpu_logits).all()):
        raise RuntimeError('Non-finite CPU logits')
    model.to(device)
    with attention_context(device):
        gpu_logits = F.linear(model.hidden(ids.to(device))[:, -1], model.embedding.weight).float().cpu()
    agreement = torch.allclose(cpu_logits, gpu_logits, atol=0.005, rtol=0.0005)
    if not agreement:
        raise RuntimeError('CPU/device FP32 logits differ beyond tolerance')
    settings = dict(max_new_tokens=24, temperature=0.8, seed=20261007, precision=precision)
    first = generate(model, tokenizer, 'Hôm nay, Việt Nam', **settings)
    second = generate(model, tokenizer, 'Hôm nay, Việt Nam', **settings)
    if first['generated_token_ids'] != second['generated_token_ids']:
        raise RuntimeError('Same-seed generation is not repeatable')
    invalid_rejected = []
    for prompt in ('', '   ', 'Việt Nam ' * model.config['context_length']):
        try:
            generate(model, tokenizer, prompt, max_new_tokens=1, precision=precision)
        except ValueError:
            invalid_rejected.append(True)
        else:
            raise RuntimeError('Invalid prompt accepted')
    # Exercise the actual 4096-position attention/RoPE, not only short prompts.
    context = model.config['context_length']
    long_ids = torch.full((1, context), tokenizer.encode('Việt')[0], device=device, dtype=torch.long)
    with attention_context(device), autocast_context(device, precision):
        last_hidden = model.hidden(long_ids)[:, -1]
    if not bool(torch.isfinite(last_hidden).all()):
        raise RuntimeError('Non-finite long-context hidden state')
    return dict(tokenizer_roundtrips=roundtrips, cpu_device_fp32_close=agreement,
                logits_max_abs_difference=float((cpu_logits - gpu_logits).abs().max()),
                same_seed_repeatable=True, invalid_prompts_rejected=len(invalid_rejected),
                context_tokens_tested=context, long_context_finite=True)


def write_samples(path, results):
    lines = ['# Raw model generations', '',
             'Uncurated outputs. Generated claims are not verified facts. Repetition is measured on token 4-grams.', '']
    for item in results:
        lines.extend([f"## {item['category']} / {item['name']} / {item['mode']}", '',
                      '**Prompt**', '', item['prompt'], '', '**Continuation**', '',
                      item['continuation'], '',
                      f"Tokens: {item['generated_tokens']}; stop: {item['stop_reason']}; "
                      f"tokens/s: {item['tokens_per_second']:.2f}; repeated 4-grams: {item['repeated_4gram_fraction']:.3f}", ''])
    path.write_text('\n'.join(lines), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', type=Path, required=True)
    parser.add_argument('--data', type=Path, default=ROOT / 'DataProcessed/pretrain_ready')
    parser.add_argument('--output', type=Path, required=True, help='New JSON result file')
    parser.add_argument('--revision', required=True, help='Downloaded HF commit, recorded for provenance')
    parser.add_argument('--validation-sequences', type=int, default=192, help='0 = entire validation split')
    parser.add_argument('--skip-generation', action='store_true')
    parser.add_argument('--max-new-tokens', type=int, default=160)
    parser.add_argument('--device', choices=('auto', 'cpu', 'cuda'), default='auto')
    args = parser.parse_args()
    output = args.output.resolve()
    samples_path = output.with_suffix('.samples.md')
    if output.suffix != '.json' or output.exists() or samples_path.exists():
        parser.error('Output must be a new .json file with no existing sample report')
    if args.validation_sequences < 0 or args.max_new_tokens < 1:
        parser.error('Invalid sequence/token limit')
    device = torch.device(('cuda' if torch.cuda.is_available() else 'cpu') if args.device == 'auto' else args.device)
    if device.type == 'cuda' and not torch.cuda.is_available():
        parser.error('CUDA unavailable')
    precision = 'bf16' if device.type == 'cuda' and torch.cuda.is_bf16_supported() else 'fp32'
    output.parent.mkdir(parents=True, exist_ok=True)
    directory = args.model_dir.resolve()
    print('Verifying export and validation checksums...', flush=True)
    manifest, files = verify_export(directory)
    config = read_json(directory / 'config.json')
    summary = read_json(directory / 'training_summary.json')
    validation_files = verify_validation(args.data, summary, config)
    if manifest['tokenizer_sha256'] != summary['data_checksums']['tokenizer_sha256']:
        raise RuntimeError('Training/export tokenizer mismatch')
    tokenizer = spm.SentencePieceProcessor(model_file=str(directory / 'tokenizer.model'))
    if tokenizer.vocab_size() != config['vocab_size']:
        raise RuntimeError('Vocabulary mismatch')
    for name in ('bos', 'eos', 'pad', 'unk'):
        if getattr(tokenizer, name + '_id')() != config[name + '_token_id']:
            raise RuntimeError(f'Special token mismatch: {name}')
    model = CausalLM(config)
    state = load_file(str(directory / 'model.safetensors'))
    if not all(bool(torch.isfinite(tensor).all()) for tensor in state.values()):
        raise RuntimeError('Non-finite weights')
    model.load_state_dict(state, strict=True)
    del state
    model.eval()
    parameters = sum(p.numel() for p in model.parameters())
    if parameters != manifest['parameters']:
        raise RuntimeError('Parameter count mismatch')
    if device.type == 'cuda':
        torch.cuda.reset_peak_memory_stats(device)
    print('Running CPU/device, tokenizer, seed and context checks...', flush=True)
    checks = technical_checks(model, tokenizer, device, precision)
    report = dict(created_at=datetime.now(timezone.utc).isoformat(),
                  repo_id=manifest['repo_id'], revision=args.revision,
                  model_dir=str(directory), source_checkpoint=manifest['source_checkpoint'],
                  parameters=parameters, export_files_verified=files,
                  validation_files_verified=validation_files, technical_checks=checks,
                  runtime=dict(python=platform.python_version(), torch=str(torch.__version__),
                               cuda=torch.version.cuda, numpy=np.__version__,
                               sentencepiece=spm.__version__, safetensors=safetensors.__version__,
                               device=str(device), precision=precision,
                               gpu=torch.cuda.get_device_name(device) if device.type == 'cuda' else None),
                  generations=[], status='in_progress')
    atomic_json(output, report)
    if not args.skip_generation:
        # Short warmup; reported speeds are this implementation, which has no KV cache.
        generate(model, tokenizer, 'Việt Nam', max_new_tokens=4, precision=precision)
        for category, name, prompt in PROMPTS:
            for mode, temperature in (('greedy', 0.0), ('sampling', 0.8)):
                result = generate(model, tokenizer, prompt, max_new_tokens=args.max_new_tokens,
                                  temperature=temperature, top_k=50, top_p=0.9,
                                  seed=20261007, precision=precision)
                result.update(category=category, name=name, mode=mode,
                              tokens_per_second=result['generated_tokens'] / result['seconds'],
                              repeated_4gram_fraction=repetition_fraction(result['generated_token_ids']))
                report['generations'].append(result)
                atomic_json(output, report)
                print(f"Generation {len(report['generations'])}/40: {name}/{mode}", flush=True)
        write_samples(samples_path, report['generations'])
    dataset = CausalTokenDataset(args.data, 'validation')
    training = dict(summary['training_config']['training'], precision=precision)
    limit = args.validation_sequences or None
    print(f'Validation: {min(limit or len(dataset), len(dataset))}/{len(dataset)} sequences...', flush=True)
    started = time.perf_counter()
    metrics = evaluate(model, dataset, training, device, sequence_limit=limit)
    metrics.update(perplexity=math.exp(metrics['loss']), seconds=time.perf_counter() - started,
                   total_validation_sequences=len(dataset), full_split=metrics['sequences'] == len(dataset))
    report['validation'] = metrics
    report['best_training_validation_loss_reference_only'] = summary['best_observed_full_validation_loss']
    if device.type == 'cuda':
        report['peak_allocated_gpu_mib'] = torch.cuda.max_memory_allocated(device) / 2 ** 20
        report['peak_reserved_gpu_mib'] = torch.cuda.max_memory_reserved(device) / 2 ** 20
    report['status'] = 'completed'
    atomic_json(output, report)
    print(json.dumps(metrics, indent=2), flush=True)
    print(f'Result: {output}', flush=True)


if __name__ == '__main__':
    main()