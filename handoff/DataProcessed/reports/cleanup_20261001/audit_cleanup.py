"""One-off cleanup audit: never writes inside the protected dataset or runs."""
import argparse
import gzip
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(r'D:\AgentContentVietnamese')
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scripts'))
from prepare_news_inventory import file_sha
import verify_pretrain_ready
from train_pretrain import data_identity


def inventory():
    result = {}
    for name in ('DataProcessed/pretrain_ready', 'runs', 'scripts', 'configs'):
        folder = ROOT / name
        for path in sorted(folder.rglob('*')):
            if path.is_symlink() or path.is_junction():
                raise RuntimeError(f'Unexpected link: {path}')
            if path.is_file():
                result[path.relative_to(ROOT).as_posix()] = [path.stat().st_size, file_sha(path)]
        print(f'Protected hashes completed: {folder}', flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('before', 'after'))
    args = parser.parse_args()
    snapshot = OUT / 'protected_before.json.gz'
    report = OUT / f'audit_{args.phase}.json'
    if args.phase == 'before' and (snapshot.exists() or report.exists()):
        raise RuntimeError('Refusing to overwrite the before-cleanup evidence')
    # Existing audit writes only its report. Redirect it outside pretrain_ready.
    def save_report(path, data):
        if path != ROOT / 'DataProcessed/pretrain_ready/reports/independent_verification.json':
            raise RuntimeError(f'Unexpected audit write: {path}')
        report.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    verify_pretrain_ready.atomic_json = save_report
    result = verify_pretrain_ready.audit(ROOT / 'DataProcessed/pretrain_ready')
    config = json.loads((ROOT / 'configs/pretrain_110m.json').read_text(encoding='utf-8'))
    identity = data_identity(ROOT / 'DataProcessed/pretrain_ready', config)
    current = inventory()
    if args.phase == 'before':
        with gzip.open(snapshot, 'wt', encoding='utf-8') as stream:
            json.dump(current, stream, ensure_ascii=False)
    else:
        with gzip.open(snapshot, 'rt', encoding='utf-8') as stream:
            previous = json.load(stream)
        if current != previous:
            changed = [p for p in current.keys() | previous.keys() if current.get(p) != previous.get(p)]
            raise RuntimeError(f'Protected files changed: {changed}')
    summary = dict(phase=args.phase, passed=True, protected_files=len(current),
                   protected_bytes=sum(v[0] for v in current.values()), identity=identity,
                   free_bytes=shutil.disk_usage(ROOT).free, audit=result)
    (OUT / f'verified_{args.phase}.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == '__main__':
    main()
