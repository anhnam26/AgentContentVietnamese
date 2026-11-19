"""Teach the local model from interactive OpenRouter answers."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _log(message):
    message = ''.join(char for char in str(message) if char == '\n' or char.isprintable())
    print(f'[{datetime.now():%H:%M:%S}] {message}', flush=True)


def _interactive(settings, provider, device):
    import torch
    from newsroom.distillation import PromptTeacher
    from newsroom.provider import ProviderError
    from scripts.trending_store import run_lock

    if not settings.api_key:
        raise RuntimeError('Thiếu OPENROUTER_API_KEY trong .env')
    torch.set_num_threads(4)
    if device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    with run_lock(settings.output / 'prompt_distillation'):
        _log(f'Đang nạp model 110M trên {device}…')
        session = PromptTeacher(settings, provider, device)
        _log('Nhập prompt để dạy. Dùng /ask PROMPT để hỏi riêng model 110M, /exit để thoát.')
        while True:
            try:
                prompt = input('\nPrompt> ').strip()
            except EOFError:
                return 0
            if prompt == '/exit':
                return 0
            if not prompt:
                continue
            try:
                if prompt.startswith('/ask '):
                    answer = session.answer(prompt[5:].strip())
                    _log(f'Model 110M\n{answer or "[Không sinh văn bản]"}')
                else:
                    session.teach(prompt, _log)
            except (ProviderError, ValueError) as exc:
                _log(str(exc).replace(settings.api_key, '[REDACTED]'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trends', action='store_true', help='Run one Google Trends distillation cycle')
    parser.add_argument('--trend-id', action='append', dest='trend_ids', default=[])
    parser.add_argument('--max-topics', type=int)
    parser.add_argument('--no-refresh', action='store_true')
    parser.add_argument('--no-train', action='store_true')
    parser.add_argument('--device', choices=('auto', 'cpu', 'cuda'), default='auto',
                        help='Device for interactive teaching')
    args = parser.parse_args()
    from newsroom.distillation import run_distillation
    from newsroom.provider import FreeOpenRouter
    from newsroom.settings import load_settings
    from newsroom.store import Store

    settings = load_settings(ROOT)
    store = Store(settings.database)
    provider = FreeOpenRouter(settings, store)
    try:
        if not (args.trends or args.trend_ids or args.max_topics is not None or args.no_refresh or args.no_train):
            return _interactive(settings, provider, args.device)
        result = run_distillation(settings, store, provider, {
            'trend_ids': args.trend_ids, 'max_topics': args.max_topics if args.max_topics is not None else 3,
            'refresh': not args.no_refresh, 'train': not args.no_train,
        }, lambda stage, progress: print(f'[{progress:3d}%] {stage}', flush=True))
    except KeyboardInterrupt:
        _log('Đã dừng. Các lượt hoàn tất đã được lưu.')
        return 130
    except (RuntimeError, OSError, ValueError) as exc:
        message = str(exc)
        if settings.api_key:
            message = message.replace(settings.api_key, '[REDACTED]')
        _log(message)
        return 1
    finally:
        provider.client.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.no_train and result.get('status') not in ('activated', 'trained_not_activated'):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
