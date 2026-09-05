"""Tạo và chạy song song một worker cho mỗi mục lớn của baotintuc.vn."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import BinaryIO
import unicodedata

import baotintuc_to_txt as crawler

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
WORKERS_DIR = SCRIPT_DIR / "baotintuc_workers"
LOGS_DIR = WORKERS_DIR / "logs"
STATUS_DIR = WORKERS_DIR / "status"
CHECKPOINTS_DIR = WORKERS_DIR / "checkpoints"
SHARED_RATE_FILE = WORKERS_DIR / "shared_rate.lock"
RUN_LOCK_FILE = WORKERS_DIR / "parallel_run.lock"
DEFAULT_OUTPUT_ROOT = SCRIPT_DIR / "Báo Tin Tức"


class ParallelCrawlError(RuntimeError):
    """Lỗi launcher có thể hiển thị trực tiếp."""


@dataclass(frozen=True)
class WorkerSpec:
    index: int
    major_name: str
    major_url: str
    subcategories: tuple[crawler.Section, ...]
    slug: str
    script_path: Path
    log_path: Path
    status_path: Path
    checkpoint_path: Path


@dataclass
class RunningWorker:
    spec: WorkerSpec
    process: subprocess.Popen[bytes]
    log_stream: BinaryIO
    last_status: str = ""


def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def ascii_slug(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value.casefold()).replace("đ", "d")
    ascii_text = "".join(
        character
        for character in normalized
        if unicodedata.category(character) != "Mn" and character.isascii()
    )
    parts: list[str] = []
    current: list[str] = []
    for character in ascii_text:
        if character.isalnum():
            current.append(character)
        elif current:
            parts.append("".join(current))
            current = []
    if current:
        parts.append("".join(current))
    return "-".join(parts)[:70] or "muc-khac"


def worker_specs(majors: list[crawler.MajorSection]) -> list[WorkerSpec]:
    result: list[WorkerSpec] = []
    used_slugs: set[str] = set()
    for index, major in enumerate(majors, start=1):
        base_slug = ascii_slug(major.name)
        slug = base_slug
        suffix = 2
        while slug in used_slugs:
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        used_slugs.add(slug)
        prefix = f"{index:02d}_{slug}"
        result.append(
            WorkerSpec(
                index=index,
                major_name=major.name,
                major_url=major.url,
                subcategories=major.subcategories,
                slug=slug,
                script_path=WORKERS_DIR / f"{prefix}.py",
                log_path=LOGS_DIR / f"{prefix}.log",
                status_path=STATUS_DIR / f"{prefix}.txt",
                checkpoint_path=CHECKPOINTS_DIR / f"{prefix}.json",
            )
        )
    return result


def worker_source(spec: WorkerSpec) -> str:
    args = [
        "--assigned-major-name",
        spec.major_name,
        "--assigned-major-url",
        spec.major_url,
        "--checkpoint-file",
        str(spec.checkpoint_path),
        "--error-log",
        str(DEFAULT_OUTPUT_ROOT / "_crawl_errors" / f"{spec.script_path.stem}.txt"),
        "--status-file",
        str(spec.status_path),
    ]
    for child in spec.subcategories:
        args.extend(("--assigned-subcategory-name", child.name))
        args.extend(("--assigned-subcategory-url", child.url))
    return (
        '"""Worker tự sinh; chỉ phụ trách một mục lớn của Báo Tin Tức."""\n\n'
        "from pathlib import Path\n"
        "import sys\n\n"
        "ROOT = Path(__file__).resolve().parents[1]\n"
        "if str(ROOT) not in sys.path:\n"
        "    sys.path.insert(0, str(ROOT))\n\n"
        "from baotintuc_to_txt import main\n\n"
        f"BASE_ARGS = {args!r}\n\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main(BASE_ARGS + sys.argv[1:]))\n"
    )


def generate_workers(specs: list[WorkerSpec]) -> None:
    for directory in (WORKERS_DIR, LOGS_DIR, STATUS_DIR, CHECKPOINTS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    for spec in specs:
        crawler.write_text_atomic(spec.script_path, worker_source(spec))


def discover_specs() -> list[WorkerSpec]:
    print("Đang đọc menu và mục con trên Báo Tin Tức...", flush=True)
    session = crawler.build_session()
    try:
        majors = crawler.discover_navigation(session, crawler.RateLimiter(0.0))
    finally:
        session.close()
    specs = worker_specs(majors)
    if not specs:
        raise ParallelCrawlError("Không tìm thấy mục lớn nào để tạo worker.")
    return specs


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Tự sinh một worker cho mỗi mục lớn của Báo Tin Tức và chạy tất cả "
            "song song. Mỗi worker có checkpoint riêng."
        )
    )
    parser.add_argument("-o", "--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--pages", type=int, default=0, help="0 = quét đến hết")
    parser.add_argument("--max-articles", type=int, default=0)
    parser.add_argument(
        "--article-workers",
        type=int,
        default=4,
        help="Số bài tải đồng thời bên trong mỗi worker (1-24)",
    )
    parser.add_argument(
        "--global-rps",
        type=float,
        default=30.0,
        help="Tổng request/giây của mọi worker; 0 = không giới hạn",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--reset-checkpoint", action="store_true")
    parser.add_argument(
        "--generate-only",
        action="store_true",
        help="Chỉ sinh các file worker, không chạy tải",
    )
    parser.add_argument(
        "--list-sections",
        action="store_true",
        help="In danh sách mục lớn/mục con rồi thoát",
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 0 or args.max_articles < 0:
        raise ParallelCrawlError("--pages và --max-articles không được âm.")
    if not 1 <= args.article_workers <= 24:
        raise ParallelCrawlError("--article-workers phải từ 1 đến 24.")
    if not math.isfinite(args.global_rps) or args.global_rps < 0:
        raise ParallelCrawlError("--global-rps phải là số hữu hạn không âm.")


class RunLock:
    """Ngăn vô tình chạy hai launcher Báo Tin Tức cùng lúc."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle: BinaryIO | None = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            elif fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise ParallelCrawlError(
                "Một baotintuc_parallel.py khác đang chạy. Không khởi động trùng worker."
            ) from exc
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode("ascii"))
        handle.flush()
        self.handle = handle
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self.handle is not None:
            try:
                if msvcrt is not None:
                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            self.handle.close()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def start_workers(specs: list[WorkerSpec], args: argparse.Namespace) -> list[RunningWorker]:
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    error_dir = output_root / "_crawl_errors"
    error_dir.mkdir(parents=True, exist_ok=True)
    delay = 0.0 if args.global_rps == 0 else 1.0 / args.global_rps
    running: list[RunningWorker] = []
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["BAOTINTUC_SKIP_CACHE_CLEANUP"] = "1"
    for spec in specs:
        try:
            spec.status_path.unlink(missing_ok=True)
        except OSError:
            pass
        log_stream = spec.log_path.open("wb")
        command = [
            sys.executable,
            "-B",
            "-u",
            str(spec.script_path),
            "--output-root",
            str(output_root),
            "--checkpoint-file",
            str(spec.checkpoint_path),
            "--error-log",
            str(error_dir / f"{spec.script_path.stem}.txt"),
            "--status-file",
            str(spec.status_path),
            "--workers",
            str(args.article_workers),
            "--delay",
            f"{delay:.9f}",
        ]
        if args.global_rps > 0:
            command.extend(("--shared-rate-file", str(SHARED_RATE_FILE)))
        if args.pages:
            command.extend(("--pages", str(args.pages)))
        if args.max_articles:
            command.extend(("--max-articles", str(args.max_articles)))
        if args.overwrite:
            command.append("--overwrite")
        if args.reset_checkpoint:
            command.append("--reset-checkpoint")
        try:
            process = subprocess.Popen(
                command,
                cwd=str(SCRIPT_DIR.parent),
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            log_stream.close()
            raise
        running.append(RunningWorker(spec, process, log_stream))
    return running


def terminate_workers(workers: list[RunningWorker]) -> None:
    active = [worker for worker in workers if worker.process.poll() is None]
    for worker in active:
        try:
            worker.process.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + 10.0
    while active and time.monotonic() < deadline:
        active = [worker for worker in active if worker.process.poll() is None]
        if active:
            time.sleep(0.2)
    for worker in active:
        try:
            worker.process.kill()
        except OSError:
            pass


def read_worker_status(worker: RunningWorker) -> str:
    try:
        lines = worker.spec.status_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return ""
    return crawler.normalize_text(lines[-1]) if lines else ""


def refresh_worker_statuses(workers: list[RunningWorker]) -> None:
    for worker in workers:
        status = read_worker_status(worker)
        if status:
            worker.last_status = status


class WorkerDashboard:
    """Giữ đúng một dòng trạng thái cho mỗi worker trong terminal VS Code."""

    def __init__(self, workers: list[RunningWorker]) -> None:
        self.workers = workers
        self.ansi_enabled = self._enable_ansi_terminal()
        self.screen_active = False
        self.closed = False
        self.last_lines: list[str] = []
        self.name_width = min(
            27, max((len(worker.spec.major_name) for worker in workers), default=8)
        )

    @staticmethod
    def _enable_ansi_terminal() -> bool:
        hinted = (
            sys.stdout.isatty()
            or os.environ.get("TERM_PROGRAM") == "vscode"
            or bool(os.environ.get("WT_SESSION"))
        )
        if not hinted:
            return False
        if os.name != "nt":
            return True
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
        except (AttributeError, OSError, ValueError):
            pass
        return bool(os.environ.get("TERM_PROGRAM") == "vscode")

    def lines(self) -> list[str]:
        width = max(1, shutil.get_terminal_size((160, 40)).columns - 1)
        total = len(self.workers)
        result: list[str] = []
        for index, worker in enumerate(self.workers, start=1):
            code = worker.process.poll()
            if code is None:
                state = "CHẠY"
                current = worker.last_status or f"Đang khởi động (PID {worker.process.pid})"
            elif code == 0:
                state = "XONG"
                current = worker.last_status or "Hoàn tất"
            else:
                state = "LỖI"
                current = worker.last_status or f"Xem log {worker.spec.log_path.name}"
            name = worker.spec.major_name[: self.name_width]
            line = (
                f"{index:02d}/{total:02d} [{state:<4}] "
                f"{name:<{self.name_width}} | {current}"
            )
            if len(line) > width:
                line = line[:1] if width == 1 else line[: width - 1].rstrip() + "…"
            result.append(line)
        return result

    def render(self) -> None:
        if self.closed or not self.ansi_enabled:
            return
        lines = self.lines()
        if lines == self.last_lines:
            return
        if not self.screen_active:
            sys.stdout.write("\x1b[?1049h\x1b[2J\x1b[H")
            self.screen_active = True
        for row, line in enumerate(lines, start=1):
            sys.stdout.write(f"\x1b[{row};1H\x1b[2K{line}")
        sys.stdout.write(f"\x1b[{len(lines) + 1};1H")
        sys.stdout.flush()
        self.last_lines = lines

    def close(self, *, show_final: bool) -> None:
        if self.closed:
            return
        lines = self.lines()
        if self.screen_active:
            sys.stdout.write("\x1b[?1049l")
            sys.stdout.flush()
        if show_final:
            print("\n".join(lines))
        self.closed = True


def run_parallel(specs: list[WorkerSpec], args: argparse.Namespace) -> int:
    try:
        SHARED_RATE_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    workers = start_workers(specs, args)
    dashboard = WorkerDashboard(workers)
    interrupted = False
    last_plain_update = 0.0
    try:
        while any(worker.process.poll() is None for worker in workers):
            refresh_worker_statuses(workers)
            dashboard.render()
            if not dashboard.ansi_enabled and time.monotonic() - last_plain_update >= 30:
                alive = sum(worker.process.poll() is None for worker in workers)
                print(f"Còn {alive}/{len(workers)} worker đang chạy...", flush=True)
                last_plain_update = time.monotonic()
            time.sleep(0.25)
    except KeyboardInterrupt:
        interrupted = True
        terminate_workers(workers)
    finally:
        for worker in workers:
            try:
                worker.process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            worker.log_stream.close()
        refresh_worker_statuses(workers)
        dashboard.close(show_final=True)
        try:
            SHARED_RATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    if interrupted:
        print(
            "Đã dừng các worker do launcher này tạo. Chạy lại cùng lệnh để tiếp tục "
            "từ checkpoint.",
            file=sys.stderr,
        )
        return 130
    failed = [worker for worker in workers if worker.process.returncode != 0]
    if failed:
        print(
            f"Hoàn tất với {len(failed)} worker có lỗi; xem DataRaw/baotintuc_workers/logs "
            "và thư mục _crawl_errors.",
            file=sys.stderr,
        )
        return 1
    print(f"Đã hoàn tất {len(workers)} worker Báo Tin Tức.")
    return 0


def cleanup_python_cache() -> None:
    for cache_dir in (SCRIPT_DIR / "__pycache__", WORKERS_DIR / "__pycache__"):
        if not cache_dir.is_dir():
            continue
        for item in cache_dir.glob("*baotintuc*.pyc"):
            try:
                item.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            if not any(cache_dir.iterdir()):
                cache_dir.rmdir()
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    configure_console_encoding()
    try:
        args = parse_args(argv)
        validate_args(args)
        with RunLock(RUN_LOCK_FILE):
            specs = discover_specs()
            generate_workers(specs)
            total_streams = sum(1 + len(spec.subcategories) for spec in specs)
            print(
                f"Đã sinh {len(specs)} worker cho {total_streams} luồng "
                "(mỗi mục lớn gồm Tất cả và các mục con).",
                flush=True,
            )
            if args.list_sections:
                for spec in specs:
                    print(f"{spec.index:02d}. {spec.major_name} -> {spec.script_path.name}")
                    print("    - Tất cả")
                    for child in spec.subcategories:
                        print(f"    - {child.name}")
                return 0
            if args.generate_only:
                print(f"Worker nằm tại: {WORKERS_DIR}")
                return 0
            return run_parallel(specs, args)
    except (ParallelCrawlError, crawler.CrawlError, OSError) as exc:
        print(f"Lỗi: {crawler.normalize_text(str(exc))}", file=sys.stderr)
        return 1
    finally:
        cleanup_python_cache()


if __name__ == "__main__":
    raise SystemExit(main())
