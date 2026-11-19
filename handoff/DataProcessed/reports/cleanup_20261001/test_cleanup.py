"""Safety regression tests use temporary directories only."""
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sqlite3
import cleanup_sources as cleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        cleanup.ROOT = Path(self.temp.name)
        cleanup.RAW = cleanup.ROOT / 'DataRaw'
        cleanup.DATA = cleanup.ROOT / 'DataProcessed'
        cleanup.OUT = cleanup.DATA / 'reports'
        for p in [cleanup.RAW, cleanup.OUT, cleanup.DATA / 'inventory', cleanup.DATA / 'pretrain_ready']:
            p.mkdir(parents=True, exist_ok=True)
        self.raw = cleanup.RAW / 'known.txt'
        self.raw.write_bytes(b'known')
        self.new = cleanup.RAW / 'new.txt'
        self.new.write_bytes(b'new')
        self.old = cleanup.DATA / 'inventory/old.parquet'
        self.old.write_bytes(b'old')
        self.protected = cleanup.DATA / 'pretrain_ready/keep.bin'
        self.protected.write_bytes(b'protected')
        cleanup.write('verified_before.json', {'passed': True})
        cleanup.write('scan_complete.json', {})
        self.plan(self.old)
        self.raw_plan('known.txt', hashlib.sha256(b'known').hexdigest())

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, path):
        cleanup.write('old_outputs_delete.json', [[str(path), path.stat().st_size, path.stat().st_mtime_ns]])

    def raw_plan(self, name, digest):
        with gzip.open(cleanup.OUT / 'raw_delete.jsonl.gz', 'wt', encoding='utf-8') as f:
            f.write(json.dumps([name, 5, self.raw.stat().st_mtime_ns, digest]) + '\n')

    def test_known_only(self):
        cleanup.apply()
        self.assertFalse(self.raw.exists())
        self.assertFalse(self.old.exists())
        self.assertEqual(self.new.read_bytes(), b'new')
        self.assertEqual(self.protected.read_bytes(), b'protected')

    def test_protected_target_refused(self):
        self.plan(self.protected)
        with self.assertRaisesRegex(RuntimeError, 'Not allowlisted'):
            cleanup.apply()
        self.assertTrue(self.raw.exists())
        self.assertTrue(self.protected.exists())

    def test_changed_raw_kept(self):
        self.raw_plan('known.txt', hashlib.sha256(b'other').hexdigest())
        with self.assertRaisesRegex(RuntimeError, 'Changed raw preserved'):
            cleanup.apply()
        self.assertTrue(self.raw.exists())
        self.assertTrue(self.old.exists())

    def test_parent_escape_refused(self):
        self.raw_plan('../outside.txt', 'not_a_hash')
        with self.assertRaisesRegex(RuntimeError, 'Unsafe raw path'):
            cleanup.apply()
        self.assertTrue(self.old.exists())

    def test_scan_reconciles_snapshot_and_keeps_unknown(self):
        (cleanup.OUT / 'scan_complete.json').unlink()
        for rel in ['normalized/reports', 'normalized/manifests', 'manifests', 'pretrain']:
            (cleanup.DATA / rel).mkdir(parents=True, exist_ok=True)
        fixtures = {
            'normalized/reports/normalization_report.json': dict(complete=True, completed_shards=1, total_shards=1),
            'pretrain/ABANDONED.json': dict(use_for_training=False, superseded_by='../pretrain_ready'),
            'normalized/manifests/shards.json': [], 'manifests/shards.json': [],
            'pretrain/config.json': {}, 'reports/inventory_report.json': {},
        }
        for rel, value in fixtures.items():
            (cleanup.DATA / rel).write_text(json.dumps(value), encoding='utf-8')
        (cleanup.DATA / 'normalized/manifests/normalize.sqlite').write_bytes(b'fixture')
        db = sqlite3.connect(cleanup.DATA / 'manifests/inventory.sqlite')
        db.executescript('CREATE TABLE meta(key TEXT,value TEXT); CREATE TABLE files(path TEXT,size INTEGER,mtime_ns INTEGER,state TEXT,sha256 TEXT);')
        db.executemany('INSERT INTO meta VALUES (?,?)', [('scan_complete', '1'), ('raw_root', str(cleanup.RAW))])
        db.execute('INSERT INTO files VALUES (?,?,?,?,?)', ('known.txt', 5, self.raw.stat().st_mtime_ns, 'done', hashlib.sha256(b'known').hexdigest()))
        db.commit()
        db.close()
        cleanup.scan()
        result = json.loads((cleanup.OUT / 'scan_complete.json').read_text())
        self.assertEqual(result['delete_files'], 1)
        self.assertEqual(result['keep_files'], 1)
        self.assertEqual(result['scanned'], 2)
        with gzip.open(cleanup.OUT / 'raw_keep.jsonl.gz', 'rt', encoding='utf-8') as f:
            self.assertEqual(json.loads(next(f)), ['new.txt', 3, 'not_in_snapshot'])
        cleanup.apply()
        self.assertFalse(self.raw.exists())
        self.assertEqual(self.new.read_bytes(), b'new')
        self.assertEqual(self.protected.read_bytes(), b'protected')
        self.assertTrue((cleanup.OUT / 'metadata/pretrain/ABANDONED.json').exists())

    def test_failed_audit_refused(self):
        cleanup.write('verified_before.json', {'passed': False})
        with self.assertRaisesRegex(RuntimeError, 'audit did not pass'):
            cleanup.apply()
        self.assertTrue(self.raw.exists())


if __name__ == '__main__':
    unittest.main()
