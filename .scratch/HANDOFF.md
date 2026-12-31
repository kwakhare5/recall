# Handoff — Recall

## Current state (2026-12-31)
- Active branch: **`main`** (clean, pushed to `origin/main`, auto-deploys Vercel `https://recal1.vercel.app` + Render `https://recall-backend-6qej.onrender.com`).
- Live Neon Postgres: migrations `0001_initial.sql`, `0002_hardening_indexes_and_kill_provenance.sql`, `0003_accuracy_and_cache.sql`, and `0004_ingest_runs.sql` applied live (`public.ingest_runs` verified).
- **Waves 1–4 are merged on `main`:**
  - Wave 4 shipped shared `RECALL_API_KEY` + Next.js `/api/recall/[...path]` proxy, bounded sliding-window rate limiter (`TRUST_PROXY_HOPS` + `X-Recall-Client-IP`), HMAC `proposalToken`, cross-card `GET /search` (FTS + opt-in `?semantic=true` hybrid RRF), append-only manual kill/edit/undo + server-computed `canUndo`, SSE streaming ingest (`/cards/{id}/ingest/stream` + `event: timing`), JSON request logs + `Server-Timing` + `ingest_runs` ledger, TanStack Query + `?card=&view=&fact=` URL sync (including `lineage`), and Playwright E2E (`npm run test:e2e`).
  - `fetch_card_detail` (`backend/app/api/serializers.py`) now folds `canUndo` into its existing `facts` query via `LEFT JOIN LATERAL` against `facts_audit` (keeps it at 2 SQL queries; fixes `test_wave1_integrity.py` and `test_wave1_proof.py`).
  - `verify-recall` skill docs (`.agents/skills/verify-recall/SKILL.md` and `features/*.md`) are updated for Wave 4 routes, proxy, `canUndo`, `Server-Timing`, and Playwright E2E.
- **Last verification results:**
  - Prod `doctor.ps1`: `DOCTOR_EXIT=0` (Render `/health` `200`, `/search?q=` `200`, Vercel `/` `200`, `/app` `200`).
  - `eval/tests`: `18 passed`.
  - Targeted backend after `serializers.py` fix (`test_wave1_integrity.py`, `test_wave1_proof.py`, `test_api_cards.py`, `test_wave4_facts.py`): `18 passed`.
  - Full backend suite before `serializers.py` fix: `175 passed, 2 failed` (the 2 failures are the ones now fixed above; full 177-test rerun not repeated yet).
  - Frontend: `npm run lint`, `npm run build`, and Playwright E2E (`1 passed` via `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` pointing to `chromium-1234`) all passed on Wave 4 merge (unchanged since).
- **Wave 3 accuracy flags remain OFF by default** (`EXTRACT_CONTEXT_WINDOW=0`, `ENABLE_QUOTE_REPAIR=false`, `ENABLE_HYBRID_RRF=false`, `FRONTIER_MODEL` unset).

## Remaining work

### Not blocked (optional operator / housekeeping)
1. **Prod env vars** on Render/Vercel if you want enforcement & cost tracking live (`GET /search?q=` currently returns `200` unauthenticated): `RECALL_API_KEY` (Render + Vercel), `PROPOSAL_SIGNING_SECRET` (Render), `TRUST_PROXY_HOPS=1` (Render), `MODEL_PRICING_JSON` (Render).
2. **Untracked `.scratch/` cleanup (optional):** `wave4-safety-and-polish/` (merged/done). Keep `recall-v2-hardening/` (Tickets `08`/`13`), `verify/`, and the 4 eval helper scripts (`check_status_and_quota.py`, `embed_cache.json`, `make_split.py`, `run_ablations_cached.py`) until evals finish.
3. **Optional full rerun:** `cd backend; uv run pytest -q` to confirm `177/177` after the `serializers.py` fix.

### Blocked on Gemini API quota reset
1. **Label Eval v2 drafts:** 24 draft threads + 7 multi-thread **Card** cases under `eval/data/v2/`.
2. **Ticket `08`:** clean `23/23` `train` baseline + single-lever ablations for Wave 3 flags.
3. **Ticket `13`:** `held_out` + `FRONTIER_MODEL` ceiling eval, multi-target `fact_kills` gate, and update `/` eval table.
4. **Flip Wave 3 accuracy flags ON** only after Ticket `13` `held_out` proof passes.

### Post-v1 / out of scope
- User accounts/teams/key vault, distributed Redis rate limiting, delete-card endpoint, SSE worker cancellation on disconnect, live Slack/email sync, GitHub/Notion writeback, and fact merging.
