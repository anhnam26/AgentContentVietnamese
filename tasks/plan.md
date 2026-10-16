# Vietnamese newsroom implementation

User work source: `Ke_hoach_AI_Tieng_Viet_Google_Trends_TikTok_07-09_den_14-12-2026.txt`.
Current authorization: finish and test locally, OpenRouter free models only, no publishing to any platform. Existing Python installation and current Git branch are mandatory. Commit each independently verified unit; never push.

## Design

Keep existing corpus, checkpoints and collectors intact. Add a local FastAPI newsroom, SQLite workflow ledger and a small Vietnamese browser interface. Import existing collector artifacts and collect fresh observations through the existing robots-aware code. Group by observed trend and deduplicate article hashes; retain source independence/date/age warnings. Article paragraphs are evidence candidates, never automatically verified facts.

Human source review, script review and video review are explicit audit events. Automation may prepare draft previews without approval; it must not grant approval. Publishing is absent. Daily scheduling prepares a draft locally, is disabled until enabled, and does not publish.

Use the existing 110M export for student drafts and a live-catalog-verified `:free` OpenRouter model for structured critique/rewrite. Every remote text request enforces zero prompt/completion price and provider max_price=0; retain request intent, response ID, actual model, usage and cache. No automatic retry of an ambiguous POST. Failures are visible and recoverable; deterministic extractive drafts remain available with their actual provenance. A model response cannot confer source approval.

Current free catalog exposes text output only. Use original editorial typography/diagrams as the working illustration path, label that path honestly, and expose the unavailable AI-image capability. Vietnamese TTS uses a free service and a local fallback if available; renderer must never substitute silence for speech. Export MP4 H.264 9:16, speech, SRT/ASS and asset manifests with hashes.

Training stays separate from normal daily execution. Provide a functional supervised-tuning/feedback export path for the existing custom model, rights/provenance gates, disjoint evaluation and a >=100-prompt benchmark. Run a bounded real training experiment on explicitly first-party synthetic material; report its scope and measured results without claiming production instruction quality or external corpus licensing.

## API contract

All endpoints under `/api`; JSON errors use `detail`. Long work returns `{job_id, status}`. GET `/jobs/{job_id}` returns `{id,kind,status,stage,progress,error,result,created_at,updated_at}`. Status: queued/running/completed/failed/interrupted.

GET `/health`: `{status,service,publishing_enabled:false}`.
GET `/status`: `{counts,provider,scheduler,active_jobs}`.
GET `/models`: `{models:[{id,name,context_length}],free_only:true,selected_model}`.
POST `/collect` with `{max_urls:12}`; GET `/topics` -> `{topics:[{id,query,score,article_count,status,risks,updated_at}]}`.
GET `/topics/{id}` -> topic plus `{evidence:[{id,article_id,text,url,title,published_at,fetched_at,host}],sources,review_history}`.
POST `/topics/{id}/review`: `{decision:'approved'|'rejected'|'changes_requested',notes:string}`.
POST `/briefings`: `{topic_ids:[id],mode:'student_teacher'|'extractive',title?:string}` -> job. Evidence approval is required for reviewed output; unapproved topics may create visibly unapproved previews.
GET `/briefings` -> `{briefings:[{id,title,status,created_at,mode,video_url?,duration_seconds?}]}`.
GET `/briefings/{id}` -> above plus `{script:{title,intro,items:[{topic_id,headline,narration,evidence_ids}],outro},student_draft,teacher_review,quality,assets,review_history}`.
POST `/briefings/{id}/review`: `{decision,notes,stage:'script'|'video'}`; rendering previews never auto-approves. POST `/briefings/{id}/render` -> job.
GET `/assets/{briefing_id}/{filename}` serves only manifest-listed assets within that briefing directory.
GET `/jobs` -> `{jobs:[...]}`. GET/PUT `/scheduler`: `{enabled,hour:19,minute:0,max_topics:3}`. POST `/import` imports existing local collector state, idempotently. POST `/backup` creates a SQLite online backup and checksum.

## Delivery and verification

1. Free-provider policy, settings and request ledger: unit tests including charged model rejection, ambiguous timeout and cache.
2. Evidence workflow: source lineage, rights defaults, date/risk warnings, review invalidation, deterministic import tests.
3. Student/teacher drafts: source-ID validation, prompt-injection/unknown evidence/numeric assertions, visible failure and explicit extractive mode.
4. Speech/video: actual Vietnamese audio, decoded MP4 metadata, duration/timing and Vietnamese text image inspection.
5. Local API, persistent jobs, scheduling, crash recovery, safe asset paths and project-owned start/stop.
6. Browser UI: desktop/mobile, keyboard, actual API flows, loading/error/empty states, video playback.
7. Training/benchmark: rights-gated dataset export, finite real update, disjoint held-out metric and persisted experiment evidence.
8. Full regression, live free-model request receipts, fresh-source end-to-end run, repeated/resume/error tests, operational docs and local commits.

## Material limitations to report

Free model availability/rate limits and upstream TTS/network failures cannot be guaranteed. Do not fabricate a seven-day production pilot or human verification. Do not claim licensed news training data, a completed large CPT/SFT experiment or AI-generated images when no eligible provider exists. Persist unfinished requirements explicitly in the acceptance report.
