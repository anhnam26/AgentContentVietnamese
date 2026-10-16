"""Explicit synthetic experiment; no downloads, remote calls or daily-pipeline side effects."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from newsroom.student import load_student, sha256, EXPORT
from newsroom.training import synthetic_records, split_records, export_feedback, tune


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='runs/newsroom_training/synthetic_v1')
    parser.add_argument('--epochs', type=int, default=2)
    parser.add_argument('--records', type=int, default=30)
    parser.add_argument('--dataset', type=Path, help='Explicit rights-gated feedback JSONL; synthetic fixtures if omitted')
    parser.add_argument('--device', choices=['cpu', 'cuda'], default='cuda')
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
    report = tune(model, tokenizer, train, heldout, epochs=args.epochs, context=128, output=output)
    report.update(python=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
                  torch_version=torch.__version__, cuda_version=torch.version.cuda,
                  gpu=torch.cuda.get_device_name() if args.device == 'cuda' else None,
                  dataset_sha256=sha256(output / dataset_name),
                  benchmark_sha256=sha256(ROOT / 'data/benchmark_vi.jsonl'),
                  immutable_base_verified=sha256(EXPORT / 'model.safetensors') == report['base_model_sha256'],
                  limitations=[('Explicit rights-gated feedback data supplied by operator' if args.dataset else 'Fictional first-party synthetic examples only'),
                               'Heldout loss is not factual accuracy or production instruction quality',
                               'Adapters are experimental and not loaded by the newsroom student'])
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
