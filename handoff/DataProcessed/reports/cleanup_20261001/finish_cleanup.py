"""Wait for raw reconciliation, then clean, audit and test; fail closed."""
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import subprocess
import sys
import time
import traceback
import psutil

ROOT = Path(r'D:\AgentContentVietnamese')
OUT = Path(__file__).resolve().parent
SCAN_PID = 190532


def status(phase, **details):
    value = dict(phase=phase, updated_at=datetime.now(timezone.utc).isoformat(), **details)
    (OUT / 'status.json').write_text(json.dumps(value, indent=2), encoding='utf-8')
    print(json.dumps(value), flush=True)


def run(name, args):
    status(name)
    with (OUT / f'{name}.stdout.log').open('w', encoding='utf-8') as out, (OUT / f'{name}.stderr.log').open('w', encoding='utf-8') as err:
        subprocess.run([sys.executable, '-B', '-X', 'utf8', *args], cwd=ROOT,
                       stdout=out, stderr=err, check=True)


def main():
    for process in psutil.process_iter(['pid', 'name', 'cmdline']):
        if process.pid != psutil.Process().pid and 'python' in (process.info['name'] or '').lower():
            raise RuntimeError(f'Other Python process active; cleanup refused: {process.info}')
    if not (OUT / 'scan_complete.json').exists():
        run('scan', [str(OUT / 'cleanup_sources.py'), 'scan'])
    if (OUT / 'scan.stderr.log').stat().st_size:
        raise RuntimeError('Raw scan reported errors; deletion refused')
    plan = json.loads((OUT / 'scan_complete.json').read_text())
    before = json.loads((OUT / 'verified_before.json').read_text())
    if not before['passed'] or plan['scanned'] != plan.get('delete_files', 0) + plan.get('keep_files', 0):
        raise RuntimeError('Incomplete prerequisite evidence')
    # Validate compressed allowlist is complete, not a partial interrupted scan.
    count = size = 0
    with gzip.open(OUT / 'raw_delete.jsonl.gz', 'rt', encoding='utf-8') as stream:
        for line in stream:
            record = json.loads(line)
            count += 1
            size += record[1]
    if (count, size) != (plan['delete_files'], plan['delete_bytes']):
        raise RuntimeError('Raw allowlist count mismatch')
    for process in psutil.process_iter(['pid', 'name', 'cmdline']):
        if process.pid == psutil.Process().pid:
            continue
        if 'python' in (process.info['name'] or '').lower():
            raise RuntimeError(f'Other Python process active; cleanup refused: {process.info}')
    run('cleanup_safety_tests', [str(OUT / 'test_cleanup.py')])
    run('apply', [str(OUT / 'cleanup_sources.py'), 'apply'])
    run('after', [str(OUT / 'audit_cleanup.py'), 'after'])
    run('tests_after', ['-m', 'unittest', 'discover', '-s', str(ROOT / 'scripts'), '-p', 'test_*.py'])
    after = json.loads((OUT / 'verified_after.json').read_text())
    deleted = json.loads((OUT / 'deletion_complete.json').read_text())
    if after['identity'] != before['identity']:
        raise RuntimeError('Training data identity changed')
    retained = []
    with gzip.open(OUT / 'raw_keep.jsonl.gz', 'rt', encoding='utf-8') as stream:
        for line in stream:
            rel, size, reason = json.loads(line)
            p = ROOT / 'DataRaw' / rel
            if not p.is_file() or p.stat().st_size != size:
                raise RuntimeError(f'Retained raw file missing or changed: {p}')
            retained.append([rel, size, reason])
    net = after['free_bytes'] - before['free_bytes']
    summary = dict(passed=True, deleted=deleted, protected_files=after['protected_files'],
                   protected_bytes=after['protected_bytes'], net_free_bytes_increase=net,
                   net_free_gib_increase=net / 1024**3, retained_raw=retained,
                   training_identity=after['identity'], audit=after['audit'])
    (OUT / 'final_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    text = f'''# Conservative cleanup result

Completed: {datetime.now(timezone.utc).isoformat()}

- Raw files removed after snapshot SHA-256 comparison: {deleted.get('raw_deleted', 0):,}.
- Raw files retained as unmatched/changed: {len(retained):,}.
- Old output files removed: {deleted.get('old_deleted', 0):,}.
- Logical bytes deleted: {deleted['bytes_deleted']:,} ({deleted['bytes_deleted']/1024**3:.3f} GiB).
- Observed free-space increase: {net/1024**3:.3f} GiB (other system activity can affect this).
- All {after['protected_files']:,} protected files have identical sizes and SHA-256 before/after.
- Full dataset audit and post-cleanup unit tests passed; see logs in this directory.
- pretrain_ready, scripts, configs and runs preserved. No full training launched.

The finalized pretraining corpus is preserved. Original raw filtering/rejection
history cannot be rebuilt from the removed originals; this is not a backup of raw data.
Small provenance files are retained under metadata. Exact raw deletion candidates
and exceptions are in raw_delete.jsonl.gz and raw_keep.jsonl.gz. Old output paths
are in old_outputs_delete.json. Training source/config files were not changed.
'''
    (OUT / 'README.md').write_text(text, encoding='utf-8')
    status('completed', summary=str(OUT / 'final_summary.json'), net_free_gib_increase=net/1024**3)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        status('stopped_on_error', error=traceback.format_exc())
        raise
