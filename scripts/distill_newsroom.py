"""Teach the local model from interactive OpenRouter answers."""
import argparse
from datetime import datetime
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
    from newsroom.store import session_lock

    if not settings.api_key:
        raise RuntimeError('Thiếu OPENROUTER_API_KEY trong .env')
    torch.set_num_threads(4)
    if device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    with session_lock(settings.output / 'prompt_distillation'):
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
    parser.add_argument('--device', choices=('auto', 'cpu', 'cuda'), default='auto',
                        help='Device for interactive teaching')
    args = parser.parse_args()
    from newsroom.provider import FreeOpenRouter
    from newsroom.settings import load_settings
    from newsroom.store import Store

    settings = load_settings(ROOT)
    store = Store(settings.database)
    provider = FreeOpenRouter(settings, store)
    try:
        return _interactive(settings, provider, args.device)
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


if __name__ == '__main__':
    raise SystemExit(main())
