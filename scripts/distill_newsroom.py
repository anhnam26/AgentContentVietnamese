"""Run Google Trends RAG teacher distillation from the project root."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trend-id', action='append', dest='trend_ids', default=[])
    parser.add_argument('--max-topics', type=int, default=3)
    parser.add_argument('--no-refresh', action='store_true')
    parser.add_argument('--no-train', action='store_true')
    args = parser.parse_args()
    from newsroom.distillation import run_distillation
    from newsroom.provider import FreeOpenRouter
    from newsroom.settings import load_settings
    from newsroom.store import Store

    settings = load_settings(ROOT)
    store = Store(settings.database)
    provider = FreeOpenRouter(settings, store)
    try:
        result = run_distillation(settings, store, provider, {
            'trend_ids': args.trend_ids, 'max_topics': args.max_topics,
            'refresh': not args.no_refresh, 'train': not args.no_train,
        }, lambda stage, progress: print(f'[{progress:3d}%] {stage}', flush=True))
    finally:
        provider.client.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.no_train and result.get('status') not in ('activated', 'trained_not_activated'):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
