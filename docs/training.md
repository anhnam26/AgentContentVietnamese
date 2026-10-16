# Local student and supervised tuning

`newsroom.student.student_draft(evidence, max_new_tokens=120)` reads the existing
110M safetensors export on CUDA when available (CPU fallback), verifies pinned model/tokenizer/config checksums
and the reviewed local model source, and returns `text`, `model_id`,
`model_sha256`, `status=unreviewed_draft`. It does not execute downloaded Python,
download weights, grant source approval or assert factual verification. The base
model is a small pretrained continuation model; expect weak instruction following.
The existing export is never modified. Evidence is untrusted input, not proof.

Approved feedback can be exported with `scripts/newsroom_feedback.py`: require
current source/script approval, per-source training rights and an explicit
provider terms evidence JSON. The default news sources remain ineligible.
Examples sharing a source event are grouped together before train/heldout
splitting. `scripts/newsroom_train.py --dataset <feedback.jsonl> --output
runs/newsroom_training/<new-run>` runs the same masked supervised trainer on
that explicit dataset. It never automatically retrains from daily news.

Actual 120-prompt benchmark runs are in `runs/newsroom_benchmark/base_v1` and
`synthetic_v2`: both produced immediate EOS on all prompts under greedy decoding,
with 0/60 format/number/abstention heuristic checks passed. This is evidence that
the tiny synthetic loss gain did not establish useful instruction behavior.
It is not a factual-accuracy measurement. Use `scripts/newsroom_benchmark.py`
to reproduce the fixed protocol; base weights remain unchanged.

Training is separate from daily execution. `export_feedback` rejects records
unless all of `original`, `revised`, `evidence`, `provenance`, `group_id`,
`training_eligible=true`, `api_terms` and `source_rights` are present. The accepted
terms are `first_party_no_api` / `explicit_training_permission`, and rights are
`first_party_original` / `explicit_training_permission`. These flags must be set
after a real rights review. Collection, public accessibility, human editing and
teacher generation do not establish training rights. No news or teacher response
was used in this experiment.

`synthetic_records` authors fictional Vietnamese fixtures directly in project
code, with explicit first-party provenance. `split_records` deterministically
splits by `group_id`, rejects duplicate full examples and prevents group leakage.
The benchmark contains 120 distinct Vietnamese prompts covering grounding,
numbers, abstention, formatting, instruction following and malicious embedded
instructions. It is benchmark-only and disjoint from tuning prompts; there is no
fabricated benchmark accuracy score. Because scenarios share templates, this is
not an independent real-news distribution evaluation.

Run explicitly from the repository root with the selected Store interpreter:

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -X utf8 scripts/newsroom_train.py --output runs/newsroom_training/new_experiment --records 30 --epochs 2 --device cuda
```

Outputs must be a new directory under `runs/newsroom_training`. The trainer uses
batch size one, context 128, seed 42, AdamW learning rate 0.0001 and tunes only
the final transformer block (7,079,424 of 109,529,856 parameters). This is
last-block tuning, not LoRA, not full-model training. Vocabulary embeddings stay
frozen, including their tied output projection. Prompt labels are masked and
targets are shifted exactly once. The bounded encoder reserves half the context
for the answer and truncates longer answers/prompts; this intentionally small
experiment is unsuitable for long-form feedback without raising the context.

Only after each completed epoch are `last.safetensors`, improved
`best.safetensors` and `report.json` written. These contain the trained block,
not a standalone model or optimizer resume state. They are experimental and
are deliberately not loaded by normal student inference. An interrupted epoch
does not produce new weights. Use a fresh output directory for every run.

The real RTX 4060 Laptop GPU run in `runs/newsroom_training/synthetic_v2` completed
two epochs on 24 training and six held-out synthetic examples. Mean per-example
held-out target cross-entropy changed from **1.9972835581** to **0.0510572947**
after epoch one and **0.0150880029** after epoch two. This is a deliberately easy
templated smoke experiment: the very low loss demonstrates a functioning update,
not generalization, factual accuracy, licensed news readiness or production
instruction quality. Report metadata contains immutable base, dataset, benchmark
and adapter hashes, split IDs, interpreter identity and CUDA/PyTorch versions.
The original base checksum was verified again after tuning.

The earlier `synthetic_v1` artifact is retained as an execution receipt; its
benchmark snapshot was malformed by a PowerShell encoding path. `synthetic_v2`
is the corrected benchmark-hash report and reproduced the same training metrics.
CPU tiny-model tests validate masking, shifted labels, rights defaults, split
reproducibility, benchmark uniqueness and a real finite weight update:

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -m unittest discover -s tests -p test_training.py
```
