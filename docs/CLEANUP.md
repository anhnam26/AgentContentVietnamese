# Cleanup

Runtime keeps the source collector, newsroom pipeline, pinned model export,
`configs/`, `tests/` and operational documentation. Runtime data stays under
`runs/` and is ignored by Git.

The cleanup removed editor settings, the unused synthetic benchmark dataset,
legacy training script, Hugging Face caches and Python bytecode caches. It keeps
`.env`, model weights, tokenizer, export manifest, SQLite state and active
adapters.
