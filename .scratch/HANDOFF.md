# Handoff — Recall

## Current state (2026-12-31)
- Active branch: **`main`** (clean, pushed to `origin/main`, auto-deployed to Vercel `https://recal1.vercel.app` + Render `https://recall-backend-6qej.onrender.com`). All 8 merged feature branches deleted.
- Live Neon Postgres: migrations `0001`, `0002`, and `0003_accuracy_and_cache.sql` applied live (`0` cards/sources/facts as of `2026-12-31`).
- **All zero-LLM Wave 1–3 code is complete on `main`** (Tickets `01`–`07`, `09`–`12`, code-review bug fixes, conditional `If-None-Match`/`304`/`since`, versioned comment edits `:edit:<hash8>`, incremental `prior_messages`, direct `commit_accepted_proposals` DB cache).
- **Wave 3 accuracy flags remain OFF by default** (`EXTRACT_CONTEXT_WINDOW=0`, `ENABLE_QUOTE_REPAIR=false`, `ENABLE_HYBRID_RRF=false`, `FRONTIER_MODEL` unset) until Eval v2 `held_out` proof passes.
- **Clutter cleaned:** deleted 20 obsolete `.scratch/` probe scripts and `eval/results/pilot-*` folders. Kept `eval/data/threads/` (8 threads referenced by `eval/data/v2/cards.json`), `eval/results/baseline-36-*`, `ablation-train-j065-base`, and `stage1-rebaseline-46`.

## Remaining work

### A. Waiting on Gemini API quota reset
1. Label the 24 Eval v2 draft threads + 7 multi-thread **Card** cases under `eval/data/v2/`.
2. **Ticket `08`:** clean `23/23` `train` baseline + single-lever ablations for Ticket `11`/`12` flags.
3. **Ticket `13`:** `held_out` + `FRONTIER_MODEL` ceiling eval, multi-target `fact_kills` gate, and update `/` eval table.

### B. Waiting on user `"go on Wave 4"`
4. **Wave 4 spec & 6 tickets:** `.scratch/wave4-safety-and-polish/spec.md` + `issues/01`–`06` (shared `RECALL_API_KEY` + Next.js proxy, in-memory rate limit, HMAC `proposalToken`, cross-card `GET /search`, append-only manual kill/edit/undo, SSE streaming ingest, JSON logs + `Server-Timing` + additive migration `0004` `ingest_runs`, `@tanstack/react-query`, `?card=&view=&fact=` URL sync, Playwright E2E).
