# Local student learning

The existing custom 110M model remains immutable. Pinned base, tokenizer, config and model-source hashes are checked before loading. Training and inference share the same Vietnamese source-to-draft prompt. Activated adapters are read from `runs/newsroom/learning/active.json`; explicit adapters support isolated experiments. Each adapter must match its checksum, immutable base, exact final-block tensor set, shapes and finite weights.

`observe_feedback(settings, store, briefing_id)` automatically collects each teacher corrected story with source snippets, raw student output, source revision hashes and teacher request/model. No human approval is required. Source grounding, a completed teacher receipt, source training rights and provider training permission are required. Supported source metadata is structured `training_rights` or verified `training_eligible`, `license` and `rights_evidence`. Provider `training_terms` must contain `permission=explicit_training_permission`, `reference`, `verified_at` and exact `model`. Public availability or model-weight licensing alone does not establish hosted API output rights. Current empty source policies leave live news ineligible. Exact missing conditions appear in Vietnamese through `learning_status`.

`run_learning(settings, store, progress=None)` rechecks source snapshots, groups connected topics to prevent leakage, splits eligible data, writes dataset hashes and trains a bounded final-block adapter. Configuration is `configs/learning.json`, overridable through Store config `learning` within checked bounds. Defaults: 10 minimum/64 maximum examples, two epochs, context 512, 96 generated tokens, learning rate 0.0001. Collected examples are never called trained; only the training split counts as trained. Simultaneous runs are rejected. Call `recover_learning(settings, store)` once at service startup to release interrupted run records.

Prompt labels are masked, targets shifted once, terminal EOS preserved under truncation. Embeddings stay frozen. Only after a completed epoch are `last.safetensors`, `best.safetensors` and `report.json` saved. These are final-block weights, not standalone models or optimizer resume checkpoints.

Activation requires actual heldout generation improvement, no passing example regression and at least 80% passing bounded generation checks. Loss alone cannot activate. Reports retain actual before/after outputs, numeric support, reference-word precision and repetition checks. These are heuristics, not factual verification or broad instruction competence. Real updates failing the gate report `trained_not_activated`. Passing activation is automatic. Train/evaluation assignments persist across runs using event and source aliases; historical conflicts are excluded. Insufficient independent groups return a status without training. Registry publication failures roll back activation; the database is the service's checkpoint authority.

Run an explicit first-party fictional experiment using the permitted Store Python:

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -X utf8 scripts/newsroom_train.py --output runs/newsroom_training/new_experiment --records 40 --epochs 3 --context 256 --device cuda
```

`--dataset` accepts eligible feedback JSONL instead. Use a new output directory. The command records first-token diagnostics, actual heldout generation, model/dataset/benchmark hashes and interpreter/CUDA identity. It does not activate synthetic weights in the main service.

The actual RTX 4060 Laptop run `runs/newsroom_training/u3_synthetic_v1` trained 32 fictional examples with eight heldout for three epochs. Heldout loss changed 2.0698068589 → 0.0013032387. Generation checks improved 0/8 → 8/8, all exactly matching references. This is an easy templated task, not licensed news or broad generalization.

The unchanged 120-prompt instruction benchmark was rerun at `runs/newsroom_benchmark/u3_base_v1` and `u3_synthetic_v1`: both still produced 120 empty outputs and 0/60 applicable checks passed. The base produces nonempty but repetitive/hallucinated text under the newsroom prompt. This demonstrates prompt-distribution sensitivity; no forced EOS suppression was used.

An isolated real automatic-loop execution at `runs/newsroom_training/u3_automatic_fixture_loop` exercised durable records → CUDA training → generation evaluation → automatic activation, using its own SQLite DB and registry. It reported activated, 32 trained/eight heldout, 0/8 → 8/8 passing generation checks. Its dataset origin is explicitly `project_authored_synthetic_v1`. Main newsroom DB and active model were untouched. This proves the mechanism, not completed live-news learning.

Focused verification:

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -X utf8 -m unittest discover -s tests -p test_learning.py
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -X utf8 -m unittest discover -s tests -p test_training.py
```
