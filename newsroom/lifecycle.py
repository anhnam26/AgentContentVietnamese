"""Idempotent start/stop of this project's verified process only."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

import psutil

from .settings import ROOT, PYTHON

STATE = ROOT / 'runs/newsroom/service.json'
PORT = 8765


def owned_process():
    if not STATE.is_file():
        return None
    try:
        state = json.loads(STATE.read_text(encoding='utf-8'))
        process = psutil.Process(state['pid'])
        command = process.cmdline()
        if abs(process.create_time() - state['created']) > .01:
            return None
        if Path(process.cwd()).resolve() != ROOT.resolve():
            return None
        if process.exe().lower() != state['executable'].lower():
            return None
        if command[1:] != state['arguments'] or 'newsroom.api:app' not in command:
            return None
        return process
    except (OSError, ValueError, KeyError, psutil.Error):
        return None


@contextmanager
def lifecycle_lock():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    path = STATE.parent / 'service.lock'
    with path.open('a+b') as handle:
        handle.seek(0)
        if path.stat().st_size == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def start():
    with lifecycle_lock():
        return _start()


def _start():
    if owned_process():
        print(f'Đã chạy: http://127.0.0.1:{PORT}')
        return 0
    STATE.parent.mkdir(parents=True, exist_ok=True)
    arguments = ['-B', '-X', 'utf8', '-m', 'uvicorn', 'newsroom.api:app', '--host', '127.0.0.1', '--port', str(PORT)]
    with (STATE.parent / 'service.log').open('ab') as log:
        process = subprocess.Popen([str(PYTHON), *arguments], cwd=ROOT, stdout=log, stderr=log,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    owned = psutil.Process(process.pid)
    STATE.write_text(json.dumps({'pid': process.pid, 'created': owned.create_time(),
                                 'executable': owned.exe(), 'arguments': arguments}), encoding='utf-8')
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError('Server không khởi động. Xem runs/newsroom/service.log; không dừng tiến trình khác theo cổng.')
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/api/health', timeout=1) as response:
                result = json.load(response)
            if result.get('service') == 'vietnamese-newsroom' and owned_process():
                print(f'Sẵn sàng: http://127.0.0.1:{PORT}')
                return 0
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(.5)
    raise RuntimeError('Server chưa sẵn sàng sau 30 giây; xem service.log')


def stop():
    with lifecycle_lock():
        return _stop()


def _stop():
    process = owned_process()
    if process is None:
        print('Không có tiến trình đang chạy thuộc phiên dự án đã ghi nhận.')
        return 0
    # Descendants are captured from the verified project process, never by port/name.
    children = process.children(recursive=True)
    targets = children + [process]
    for item in targets:
        try:
            item.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(targets, timeout=8)
    for item in alive:
        try:
            item.kill()
        except psutil.NoSuchProcess:
            pass
    STATE.unlink(missing_ok=True)
    print('Đã dừng tiến trình và các tiến trình con thuộc dự án.')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['start', 'stop', 'status'])
    args = parser.parse_args()
    if args.command == 'status':
        print('running' if owned_process() else 'stopped')
        return 0
    return start() if args.command == 'start' else stop()


if __name__ == '__main__':
    raise SystemExit(main())
