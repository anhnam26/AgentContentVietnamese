# Conservative cleanup result

Completed: 2026-10-01T02:58:46.885014+00:00

- Raw files removed after snapshot SHA-256 comparison: 2,442,473.
- Raw files retained as unmatched/changed: 56.
- Old output files removed: 6,671.
- Logical bytes deleted: 24,049,017,188 (22.397 GiB).
- Observed free-space increase: 27.917 GiB (other system activity can affect this).
- All 9,227 protected files have identical sizes and SHA-256 before/after.
- Full dataset audit and post-cleanup unit tests passed; see logs in this directory.
- pretrain_ready, scripts, configs and runs preserved. No full training launched.

The finalized pretraining corpus is preserved. Original raw filtering/rejection
history cannot be rebuilt from the removed originals; this is not a backup of raw data.
Small provenance files are retained under metadata. Exact raw deletion candidates
and exceptions are in raw_delete.jsonl.gz and raw_keep.jsonl.gz. Old output paths
are in old_outputs_delete.json. Training source/config files were not changed.
