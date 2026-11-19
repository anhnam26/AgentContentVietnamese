"""One-off allowlisted cleanup; preserves pretrain_ready, runs and code."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from contextlib import ExitStack
import gzip
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

ROOT = Path(r'D:\AgentContentVietnamese')
OUT = Path(__file__).resolve().parent
RAW = ROOT / 'DataRaw'
DATA = ROOT / 'DataProcessed'
sys.path.insert(0, str(ROOT / 'scripts'))
from prepare_news_inventory import check_crawlers_stopped, file_sha, run_lock


def write(name, value):
    (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def safe(path):
    if not path.is_relative_to(ROOT):
        raise RuntimeError(f'Outside project: {path}')
    for p in [path, *path.parents]:
        if p.is_symlink() or p.is_junction():
            raise RuntimeError(f'Link refused: {p}')
        if p == ROOT:
            break


def files(folder):
    safe(folder)
    def fail(error):
        raise error
    for base, dirs, names in os.walk(folder, followlinks=False, onerror=fail):
        for name in dirs:
            safe(Path(base) / name)
        for name in names:
            p = Path(base) / name
            safe(p)
            yield p


def scan():
    if (OUT / 'scan_complete.json').exists():
        raise RuntimeError('Scan evidence already exists')
    normalization = json.loads((DATA / 'normalized/reports/normalization_report.json').read_text())
    if not normalization['complete'] or normalization['completed_shards'] != normalization['total_shards']:
        raise RuntimeError('Normalization incomplete')
    abandoned = json.loads((DATA / 'pretrain/ABANDONED.json').read_text())
    if abandoned['use_for_training'] is not False or abandoned['superseded_by'] != '../pretrain_ready':
        raise RuntimeError('Unexpected legacy dataset')
    backup = OUT / 'metadata'
    backup.mkdir(exist_ok=True)
    for rel in ['normalized/reports/normalization_report.json', 'normalized/manifests/shards.json',
                'normalized/manifests/normalize.sqlite', 'manifests/shards.json', 'pretrain/ABANDONED.json',
                'pretrain/config.json', 'reports/inventory_report.json']:
        target = backup / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(DATA / rel, target)
    db = sqlite3.connect((DATA / 'manifests/inventory.sqlite').as_uri() + '?mode=ro', uri=True)
    meta = dict(db.execute('select key,value from meta'))
    if meta.get('scan_complete') != '1' or meta.get('raw_root') != str(RAW):
        raise RuntimeError('Unexpected inventory snapshot')
    counts = Counter()
    safe(RAW)
    def matches(item):
        p, st, row = item
        size, mtime, state, digest = row
        if state != 'done' or (st.st_size, st.st_mtime_ns) != (size, mtime):
            return item, 'not_done_or_changed'
        if file_sha(p) != digest:
            return item, 'hash_mismatch'
        after = p.stat()
        if (after.st_size, after.st_mtime_ns) != (size, mtime):
            raise RuntimeError(f'Raw changed while reading: {p}')
        return item, None
    with ThreadPoolExecutor(max_workers=12) as pool, gzip.open(OUT / 'raw_delete.jsonl.gz', 'wt', encoding='utf-8') as approved, gzip.open(OUT / 'raw_keep.jsonl.gz', 'wt', encoding='utf-8') as kept:
        def process(batch):
            for (p, st, row), reason in pool.map(matches, batch):
                rel = p.relative_to(RAW).as_posix()
                if reason:
                    kept.write(json.dumps([rel, st.st_size, reason], ensure_ascii=False) + '\n')
                    counts['keep_files'] += 1
                    counts['keep_bytes'] += st.st_size
                else:
                    approved.write(json.dumps([rel, row[0], row[1], row[3]], ensure_ascii=False) + '\n')
                    counts['delete_files'] += 1
                    counts['delete_bytes'] += st.st_size
                counts['scanned'] += 1
            print(dict(counts), flush=True)
        stack = [RAW]
        batch = []
        while stack:
            folder = stack.pop()
            safe(folder)
            with os.scandir(folder) as it:
                for entry in it:
                    st = entry.stat(follow_symlinks=False)
                    if getattr(st, 'st_file_attributes', 0) & 0x400:
                        raise RuntimeError(f'Reparse point refused: {entry.path}')
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    p = Path(entry.path)
                    rel = p.relative_to(RAW).as_posix()
                    row = db.execute('select size,mtime_ns,state,sha256 from files where path=?', (rel,)).fetchone()
                    if row is None:
                        kept.write(json.dumps([rel, st.st_size, 'not_in_snapshot'], ensure_ascii=False) + '\n')
                        counts['keep_files'] += 1
                        counts['keep_bytes'] += st.st_size
                        counts['scanned'] += 1
                    else:
                        batch.append((p, st, row))
                    if len(batch) == 5000:
                        process(batch)
                        batch.clear()
        process(batch)
    db.close()
    entries = []
    for rel in ['inventory', 'normalized', 'pretrain']:
        for p in files(DATA / rel):
            if p.name == 'inventory.lock':
                continue
            st = p.stat()
            entries.append([str(p), st.st_size, st.st_mtime_ns])
    for name in ['inventory.sqlite', 'inventory.sqlite-shm', 'inventory.sqlite-wal']:
        p = DATA / 'manifests' / name
        if p.exists():
            safe(p)
            st = p.stat()
            entries.append([str(p), st.st_size, st.st_mtime_ns])
    write('old_outputs_delete.json', entries)
    counts['old_output_files'] = len(entries)
    counts['old_output_bytes'] = sum(x[1] for x in entries)
    write('scan_complete.json', dict(counts))
    print(json.dumps(dict(counts), indent=2), flush=True)


def apply():
    proof = json.loads((OUT / 'verified_before.json').read_text())
    if not proof['passed']:
        raise RuntimeError('Pre-cleanup audit did not pass')
    plan = json.loads((OUT / 'scan_complete.json').read_text())
    entries = json.loads((OUT / 'old_outputs_delete.json').read_text())
    allowed = [DATA / name for name in ('inventory', 'normalized', 'pretrain')]
    dbfiles = {DATA / 'manifests' / name for name in ('inventory.sqlite', 'inventory.sqlite-shm', 'inventory.sqlite-wal')}
    for name, size, mtime in entries:
        p = Path(name)
        safe(p)
        if not (any(p.is_relative_to(folder) for folder in allowed) or p in dbfiles):
            raise RuntimeError(f'Not allowlisted: {p}')
        if p.exists() and (p.stat().st_size, p.stat().st_mtime_ns) != (size, mtime):
            raise RuntimeError(f'Old output changed: {p}')
    counts = Counter()
    start = time.monotonic()
    def delete_raw(item):
        rel, size, mtime, digest = item
        p = RAW / rel
        if not p.exists():
            return 'already_absent', 0, rel
        st = p.lstat()
        if getattr(st, 'st_file_attributes', 0) & 0x400:
            raise RuntimeError(f'Reparse point refused: {p}')
        if (st.st_size, st.st_mtime_ns) != (size, mtime) or file_sha(p) != digest:
            return 'changed_raw_kept', 0, rel
        after = p.stat()
        if (after.st_size, after.st_mtime_ns) != (size, mtime):
            raise RuntimeError(f'Raw changed while reading: {p}')
        p.unlink()
        return 'raw_deleted', size, rel
    with ThreadPoolExecutor(max_workers=12) as pool, gzip.open(OUT / 'raw_delete.jsonl.gz', 'rt', encoding='utf-8') as stream, gzip.open(OUT / 'deletion_events.jsonl.gz', 'at', encoding='utf-8') as log:
        def process(batch):
            for event, size, rel in pool.map(delete_raw, batch):
                counts[event] += 1
                counts['bytes_deleted'] += size
                if event == 'changed_raw_kept':
                    log.write(json.dumps([event, rel]) + '\n')
            print(dict(counts), flush=True)
            log.write(json.dumps(dict(counts)) + '\n')
            log.flush()
        batch = []
        parents = set()
        for line in stream:
            item = json.loads(line)
            rel = item[0]
            p = RAW / rel
            if not p.is_relative_to(RAW) or '..' in Path(rel).parts:
                raise RuntimeError('Unsafe raw path')
            if p.parent not in parents:
                safe(p.parent)
                parents.add(p.parent)
            batch.append(item)
            if len(batch) == 5000:
                process(batch)
                batch.clear()
        process(batch)
        if counts['changed_raw_kept']:
            raise RuntimeError('Changed raw preserved; old outputs retained for review')
        for name, size, mtime in entries:
            p = Path(name)
            safe(p)
            if p.exists():
                if (p.stat().st_size, p.stat().st_mtime_ns) != (size, mtime):
                    raise RuntimeError(f'Old output changed: {p}')
                p.unlink()
                counts['old_deleted'] += 1
                counts['bytes_deleted'] += size
                log.write(json.dumps(['deleted', name, size]) + '\n')
    for folder in [RAW, *allowed]:
        for base, dirs, names in os.walk(folder, topdown=False, followlinks=False):
            p = Path(base)
            safe(p)
            if not any(p.iterdir()):
                p.rmdir()
    write('deletion_complete.json', dict(counts, seconds=time.monotonic()-start, plan=plan,
                                       free_bytes=shutil.disk_usage(ROOT).free))
    print(json.dumps(dict(counts), indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('scan', 'apply'))
    args = parser.parse_args()
    check_crawlers_stopped(RAW)
    with ExitStack() as stack:
        stack.enter_context(run_lock(DATA))
        if (DATA / 'normalized').exists():
            stack.enter_context(run_lock(DATA / 'normalized'))
        (scan if args.phase == 'scan' else apply)()
