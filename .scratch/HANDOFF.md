# Handoff — Recall

## Current state (2026-12-31)
- Active local branch: **`feat/recall-v2-hardening`** (head commit right after `96f1a21` adds `JOURNAL.md`/`TASKS.md` updates; **not** pushed or merged to `main` `88e0e16`).
- Docs synced: `GLOSSARY.md` (`2995d1d`), `ARCHITECTURE.md` (`96f1a21`), `TASKS.md`, `JOURNAL.md`, `.scratch/recall-v2-hardening/spec.md` + `issues/01`–`13`.
- **Completed on branch:**
  - **Waves 1–2 (Tickets `01`–`07`)** + full two-axis `code-review` fix pass (`a99fb05`).
  - **Ticket `09` (Option A):** `backend/migrations/0003_accuracy_and_cache.sql` + DB cache helpers in `embedding_cache.py`. **Live Neon DB NOT permanently migrated yet** (verified twice idempotently inside rolled-back tx via `test_wave3_migration_0003.py`).
  - **Ticket `10`:** GitHub `/pulls/{n}` metadata (`pr_merged`, `pr_draft`, `merged_by`, `closed_at`), `html_url`, `author_association`, `review_state`, `content_hash`, conditional `ETag`/`If-None-Match` (`304`) & `since`, and `detect_edited_messages()`.
  - **Real 2-connection Neon race test:** `backend/tests/test_concurrency_neon.py` (verifies `[200, 404|409]` on simultaneous `resolve_conflict`, cleans up temp card).
- **Important Option A warning:** Do **not** run `backend/tests/test_db_schema.py::test_migrations_are_idempotent_and_constraints_hold` until ready to apply `0003` live to Neon (`run_migrations` applies all `*.sql` files).
- **No Groq key required** for any code task: `config.py` accepts `GEMINI_CHAT_API_KEY` or `GROQ_API_KEY` for live chat; all code/unit/Neon work uses `httpx.MockTransport` at the LLM boundary. Only **Tickets `08` & `13`** (bulk LLM evals) need a live chat key with quota.

## Remaining work (continue in new chat, in order)

### Part A — Zero LLM quota needed
1. **Targeted `prune-tests`:** rewrite the 5 `_FakeCursor` tests in `backend/tests/test_api_ingest_commit.py` to use real rolled-back Neon Postgres (keep `httpx.MockTransport` only for external HTTP); delete brittle SQL-text assertions.
2. **Eval v2 dataset upgrade:** fetch 20–25 reversal/conflict-heavy public GitHub threads (≥60% PRs, 40–100 comment threads) + 5–8 multi-thread **Card** cases from the 6 repo families as `review_status: "draft"` (target `held_out`: ≥40 dead facts, ≥15 conflict groups).
3. **Wire Ticket `11` code** (behind flags/defaults): existing card **Lane** labels, read-only sliding-window prior context (`context_only`), PR review `path`/`diff_hunk`, intra-message claim dedup, 1-shot verbatim quote repair.
4. **Wire Ticket `12` code** (always-on provenance/audit/ADR 0006; flag-gated retrieval/escalation): wire `0003` columns, `confirm` provenance (`confirms_fact_id`, `confirmed_count`, `last_confirmed_at`), `facts_audit`, ADR 0006 `(embedding_model, embedding_dim)` scoping, hybrid `pgvector` + `tsvector` RRF (`ENABLE_HYBRID_RRF`), rich judge context, opt-in `FRONTIER_MODEL` escalation.

### Part B — Approval / quota gates
5. **Apply `0003_accuracy_and_cache.sql` live to Neon** (after user confirms).
6. **Ticket `08` (quota):** clean `23/23` `train` baseline (`run_ablations_cached.py` already calls production `judge_fact` and uses composite `model|dim|task_type|text` keys) + single-lever checks.
7. **Ticket `13` (quota):** `held_out` + frontier ceiling, multi-target `fact_kills` gate, update `/` eval table.
8. **Ship:** merge `feat/recall-v2-hardening` → `main`, push, deploy (Vercel + Render).

### Part C — Wave 4 follow-up spec (separate branch after merging Waves 1–3)
- **Public safety first:** API auth, rate limiting, server-signed proposal tokens.
- **Product polish:** `GET /search`, post-commit undo/edit/manual-kill UI, TanStack Query + URL-synced nav, SSE streaming ingest, structured JSON logs / `Server-Timing`, cost ledger, Playwright E2E.

## Honest eval dataset baseline (audited 2026-12-31)
- `46` verified threads, `593` facts: `545` live (91.9%), `27` dead (4.6%, 14 threads), `21` conflict (3.5%, 8 groups).
- `30/46` (65%) threads have 0 dead & 0 conflict; `34` issues vs `12` PRs; median `18` msgs (max `23`); `0` multi-thread Card tests; `56` `[bot]` facts; `6` claims `<4` words; `3` exact duplicate claims.
- `train`: `14` dead / `4` conflict groups; `held_out`: `13` dead / `4` conflict groups.

## Verified last runs
- `uv run pytest tests/test_wave3_migration_0003.py tests/test_concurrency_neon.py tests/test_wave1_foundations.py -k "migration_0003 or concurrent_resolve or sends_auth_header" -v` → `3 passed in 5.69s`.
- `eval/tests` → `18 passed in 14.45s`; `frontend` `npm run lint; npm run build` → exit 0.
- `test_wave3_github.py` (`2/2`), `test_ingest.py` (`7/7`), remaining `test_wave1_foundations.py` (`4/4`) → passed.

## Exact resume prompt for new chat
> Read `.scratch/HANDOFF.md` and `.scratch/recall-v2-hardening/spec.md`. On `feat/recall-v2-hardening`, execute Part A in order: (1) targeted `prune-tests` on `test_api_ingest_commit.py`, (2) fetch Eval v2 zero-LLM reversal/PR/multi-thread drafts, (3) Ticket `11` code, (4) Ticket `12` code (no Groq key needed; mock external HTTP only). Pause before applying `0003` live, running Tickets `08`/`13`, or pushing/merging to `main`. Then we'll spec Wave 4 separately.
