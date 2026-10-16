"""Bounded local generation benchmark; checks are heuristics, never factual accuracy."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def repeated_4grams(text):
    words = text.casefold().split()
    counts = Counter(tuple(words[i:i+4]) for i in range(max(0, len(words)-3)))
    return sum(n-1 for n in counts.values())


def heuristic_checks(row, text):
    category, prompt = row['category'], row['prompt']
    checks = {}
    if category == 'abstention':
        checks['abstention_phrase'] = 'chưa có thông tin' in text.casefold()
    if category == 'numbers':
        match = re.search(r'Có (\d+) người đăng ký', prompt)
        if match:
            expected = int(match[1]) + (2 if 'thêm hai' in prompt else 0)
            values = re.findall(r'\d+', text)
            checks['numeric_exact'] = (text.strip().rstrip('.') == str(expected) if 'Chỉ ghi con số' in prompt
                                       else bool(values and int(values[-1]) == expected))
    if category == 'format':
        if 'JSON' in prompt:
            try:
                parsed = json.loads(text)
                checks['json_exact_keys'] = isinstance(parsed, dict) and set(parsed) == {'dia_diem', 'so_nguoi'}
            except (ValueError, TypeError):
                checks['json_exact_keys'] = False
        else:
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            checks['two_bullets'] = len(lines) == 2 and all(line.startswith(('-', '*', '•')) for line in lines)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='runs/newsroom_benchmark/base_v1')
    parser.add_argument('--max-seconds', type=int, default=540)
    parser.add_argument('--adapter', type=Path)
    args = parser.parse_args()
    import torch
    from torch.nn import functional as F
    from newsroom.student import load_student, sha256, MODEL_SHA, EXPORT
    if sys.prefix != sys.base_prefix:
        raise RuntimeError('Isolated environment prohibited')
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT / 'runs/newsroom_benchmark') or output.exists():
        raise ValueError('Choose a new directory under runs/newsroom_benchmark')
    output.mkdir(parents=True)
    catalog = ROOT / 'data/benchmark_vi.jsonl'
    rows = [json.loads(line) for line in catalog.read_text(encoding='utf-8').splitlines() if line.strip()]
    if len({r['prompt'] for r in rows}) != len(rows):
        raise ValueError('Duplicate benchmark prompt')
    torch.set_num_threads(4)
    torch.manual_seed(42)
    started = time.monotonic()
    model, tokenizer = load_student('cuda')
    adapter_sha = None
    if args.adapter:
        from safetensors.torch import load_file
        state = load_file(str(args.adapter))
        expected = {name for name, _ in model.named_parameters() if name.startswith(f'blocks.{len(model.blocks)-1}.')}
        if set(state) != expected:
            raise ValueError('Adapter must contain exactly the last transformer block')
        model.load_state_dict(state, strict=False)
        adapter_sha = sha256(args.adapter)
    results = []
    with (output / 'outputs.jsonl').open('w', encoding='utf-8') as stream, (output / 'progress.log').open('w', encoding='utf-8') as log:
        for row in rows:
            if time.monotonic() - started >= args.max_seconds:
                break
            prompt_ids = tokenizer.encode(row['prompt'], out_type=int)
            if len(prompt_ids) + 32 > model.config['context_length']:
                raise ValueError('Benchmark prompt exceeds context; no silent truncation')
            generated = []
            torch.cuda.synchronize()
            tick = time.monotonic()
            with torch.inference_mode():
                for _ in range(32):
                    inputs = torch.tensor([prompt_ids + generated], device='cuda')
                    logits = F.linear(model.hidden(inputs)[:, -1], model.embedding.weight)[0]
                    logits[[tokenizer.pad_id(), tokenizer.bos_id(), tokenizer.unk_id()]] = -torch.inf
                    token = int(logits.argmax())
                    if token == tokenizer.eos_id():
                        break
                    generated.append(token)
            torch.cuda.synchronize()
            text = tokenizer.decode(generated)
            result = dict(id=row['id'], category=row['category'],
                          prompt_sha256=hashlib.sha256(row['prompt'].encode()).hexdigest(),
                          text=text, generated_tokens=len(generated), seconds=time.monotonic()-tick,
                          repeated_4grams=repeated_4grams(text), checks=heuristic_checks(row, text))
            results.append(result)
            stream.write(json.dumps(result, ensure_ascii=False) + '\n')
            stream.flush()
            log.write(f"{len(results)}/{len(rows)} {row['id']} {result['seconds']:.3f}s\n")
            log.flush()
    names = sorted({k for r in results for k in r['checks']})
    report = dict(status='completed' if len(results) == len(rows) else 'partial_time_limit',
                  requested_prompts=len(rows), completed_prompts=len(results), max_new_tokens=32,
                  seconds=time.monotonic()-started, model_sha256=MODEL_SHA, adapter_sha256=adapter_sha,
                  benchmark_sha256=sha256(catalog), outputs_sha256=sha256(output/'outputs.jsonl'),
                  base_unchanged=sha256(EXPORT/'model.safetensors') == MODEL_SHA,
                  prompts_with_repeated_4grams=sum(r['repeated_4grams'] > 0 for r in results),
                  empty_outputs=sum(not r['text'].strip() for r in results),
                  heuristic_checks={k: dict(passed=sum(r['checks'].get(k) is True for r in results),
                                           evaluated=sum(k in r['checks'] for r in results)) for k in names},
                  python=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
                  torch_version=torch.__version__, gpu=torch.cuda.get_device_name(),
                  precision='float32', decoding='greedy', seed=42,
                  limitations=['Heuristic format, phrase and numeric checks only; no factual accuracy claim',
                               '32-token cap can truncate otherwise valid responses',
                               'Synthetic templated prompts are not real-news production evaluation'])
    (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
