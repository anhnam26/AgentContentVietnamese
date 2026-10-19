"""Explicit synthetic experiment; no downloads, remote calls or daily-pipeline side effects."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from newsroom.student import load_student, sha256, EXPORT, generate_text, load_adapter, MODEL_SHA, build_prompt
from newsroom.training import synthetic_records, split_records, export_feedback, tune
from newsroom.learning import generation_check


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='runs/newsroom_training/synthetic_v1')
    parser.add_argument('--epochs', type=int, default=2)
    parser.add_argument('--records', type=int, default=30)
    parser.add_argument('--dataset', type=Path, help='Explicit rights-gated feedback JSONL; synthetic fixtures if omitted')
    parser.add_argument('--device', choices=['cpu', 'cuda'], default='cuda')
    parser.add_argument('--context', type=int, default=512)
    parser.add_argument('--max-new-tokens', type=int, default=96)
    parser.add_argument('--learning-rate', type=float, default=0.0001)
    args = parser.parse_args()
    import torch
    if sys.prefix != sys.base_prefix:
        raise RuntimeError('Isolated environments prohibited')
    torch.set_num_threads(4)
    torch.manual_seed(42)
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT / 'runs/newsroom_training') or output.exists():
        raise ValueError('Choose a new output under runs/newsroom_training')
    rows = ([json.loads(line) for line in args.dataset.read_text(encoding='utf-8').splitlines() if line.strip()]
            if args.dataset else synthetic_records(args.records))
    train, heldout = split_records(rows)
    output.mkdir(parents=True)
    dataset_name = 'feedback.jsonl' if args.dataset else 'synthetic.jsonl'
    export_feedback(rows, output / dataset_name)
    model, tokenizer = load_student(args.device)
    diagnostics = []
    with torch.inference_mode():
        for row in heldout:
            tokens = tokenizer.encode(build_prompt(row['evidence']), out_type=int)
            logits = model(torch.tensor([tokens], device=args.device))[0, -1]
            values, indices = logits.topk(5)
            diagnostics.append(dict(id=row['id'], prompt=build_prompt(row['evidence']),
                                    eos_logit=float(logits[tokenizer.eos_id()]),
                                    top_tokens=[dict(id=int(i), piece=tokenizer.id_to_piece(int(i)), logit=float(v))
                                                for i, v in zip(indices, values)]))
    before = [generate_text(model, tokenizer, r['evidence'], args.max_new_tokens) for r in heldout]
    (output / 'diagnostic.json').write_text(json.dumps(dict(first_token=diagnostics, before=before), ensure_ascii=False, indent=2), encoding='utf-8')
    report = tune(model, tokenizer, train, heldout, epochs=args.epochs, context=args.context,
                  lr=args.learning_rate, output=output)
    adapter = dict(path=str((output / 'best.safetensors').relative_to(ROOT)),
                   sha256=sha256(output / 'best.safetensors'), base_model_sha256=MODEL_SHA)
    load_adapter(model, adapter, ROOT)
    after = [generate_text(model, tokenizer, r['evidence'], args.max_new_tokens) for r in heldout]
    generation = [dict(id=r['id'], before=a, after=b, before_check=generation_check(a, r),
                       after_check=generation_check(b, r), reference=r['revised']) for r, a, b in zip(heldout, before, after)]
    report.update(python=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
                  torch_version=torch.__version__, cuda_version=torch.version.cuda,
                  gpu=torch.cuda.get_device_name() if args.device == 'cuda' else None,
                  dataset_sha256=sha256(output / dataset_name),
                  benchmark_sha256=sha256(ROOT / 'data/benchmark_vi.jsonl'),
                  immutable_base_verified=sha256(EXPORT / 'model.safetensors') == report['base_model_sha256'],
                  generation=generation, adapter=adapter,
                  limitations=[('Explicit rights-gated feedback data supplied by operator' if args.dataset else 'Fictional first-party synthetic examples only'),
                               'Heldout loss is not factual accuracy or production instruction quality',
                               'Synthetic experiment is not automatically activated; live-news adapter activation requires generation improvement'])
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
