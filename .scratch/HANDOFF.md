# Handoff — Recall

## Current state (2026-12-31)
- Active branch: **`main`** (clean, pushed to `origin/main`, auto-deployed to Vercel `https://recal1.vercel.app` + Render `https://recall-backend-6qej.onrender.com`).
- Live Neon Postgres: migrations `0001`, `0002`, `0003_accuracy_and_cache.sql`, and `0004_ingest_runs.sql` applied live.
- **Waves 1–4 are complete and merged on `main`:**
  - Wave 4 delivered shared `RECALL_API_KEY` + Next.js `/api/recall/[...path]` proxy, bounded sliding-window rate limiter (`TRUST_PROXY_HOPS` + `X-Recall-Client-IP`), HMAC `proposalToken`, cross-card `GET /search` (FTS + opt-in `?semantic=true` hybrid RRF), append-only manual kill/edit/undo + server-computed `canUndo`, SSE streaming ingest (`/cards/{id}/ingest/stream` + `event: timing`), JSON request logs + `Server-Timing` + `ingest_runs` cost ledger, TanStack Query + `?card=&view=&fact=` URL sync (including `lineage`), and Playwright E2E (`npm run test:e2e`).
- **Wave 3 accuracy flags remain OFF by default** (`EXTRACT_CONTEXT_WINDOW=0`, `ENABLE_QUOTE_REPAIR=false`, `ENABLE_HYBRID_RRF=false`, `FRONTIER_MODEL` unset) until Eval v2 `held_out` proof passes.
- **Clutter cleaned:** removed merged `.scratch/recall-hardening/`, `.scratch/speed-accuracy-slim/`, and `.scratch/__pycache__/`. Kept `eval/data/threads/`, `eval/results/baseline-36-*`, `ablation-train-j065-base`, `cached-extract-46-v2`, `stage1-rebaseline-46`, `.scratch/recall-v2-hardening/`, `.scratch/wave4-safety-and-polish/`, `.scratch/verify/`, and quota/eval helper scripts.

## Remaining work (waiting on Gemini API quota reset)
1. Label the 24 Eval v2 draft threads + 7 multi-thread **Card** cases under `eval/data/v2/`.
2. **Ticket `08`:** clean `23/23` `train` baseline + single-lever ablations for Ticket `11`/`12` flags.
3. **Ticket `13`:** `held_out` + `FRONTIER_MODEL` ceiling eval, multi-target `fact_kills` gate, and update `/` eval table.
