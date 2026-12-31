# Handoff — Recall

## Current state (2026-12-31)
- Active branch: **`main`** (clean, pushed to `origin/main`, auto-deploys Vercel `https://recal1.vercel.app` + Render `https://recall-backend-6qej.onrender.com`).
- Live Neon Postgres: migrations `0001_initial.sql`, `0002_hardening_indexes_and_kill_provenance.sql`, `0003_accuracy_and_cache.sql`, and `0004_ingest_runs.sql` applied live (`public.ingest_runs` verified).
- **Waves 1–4 are merged on `main`:**
  - Wave 4 shipped shared `RECALL_API_KEY` + Next.js `/api/recall/[...path]` proxy, bounded sliding-window rate limiter (`TRUST_PROXY_HOPS` + `X-Recall-Client-IP`), HMAC `proposalToken`, cross-card `GET /search` (FTS + opt-in `?semantic=true` hybrid RRF), append-only manual kill/edit/undo + server-computed `canUndo`, SSE streaming ingest (`/cards/{id}/ingest/stream` + `event: timing`), JSON request logs + `Server-Timing` + `ingest_runs` ledger, TanStack Query + `?card=&view=&fact=` URL sync (including `lineage`), and Playwright E2E (`npm run test:e2e`).
  - `fetch_card_detail` (`backend/app/api/serializers.py`) now folds `canUndo` into its existing `facts` query via `LEFT JOIN LATERAL` against `facts_audit` (keeps it at 2 SQL queries; fixes `test_wave1_integrity.py` and `test_wave1_proof.py`).
  - `verify-recall` skill docs (`.agents/skills/verify-recall/SKILL.md` and `features/*.md`) are updated for Wave 4 routes, proxy, `canUndo`, `Server-Timing`, and Playwright E2E.
- **Last verification results:**
  - Prod live rollout verified after enabling auth & observability env vars (Vercel `recal1.vercel.app` redeployed first, then Render `dep-dcr3khss728c73ev6ec0` live):
    - Render `/health` `200`, direct unauth `/search?q=` `401`, direct unauth `/cards` `401`.
    - Vercel `/api/recall/cards` `200` (with `Server-Timing`), `/api/recall/search?q=` `200`, `/` `200`, `/app` `200`.
  - Full backend suite after `serializers.py` fix: **`177 passed in 142.51s (0:02:22)`**.
  - `eval/tests`: `18 passed` (prior run, unchanged).
  - Eval v2 draft labels: **`24/24` threads, `531/531` verbatim-verified facts (`395` live / `105` dead / `31` conflict, `0` validation errors)** + **`11` verified `cross_thread_links`** across the 7 multi-thread **Card** cases in `eval/data/v2/cards.json` (`review_status: "draft"`).
  - Frontend: `npm run lint`, `npm run build`, and Playwright E2E (`1 passed`) all passed on Wave 4 merge (unchanged since).
- **Prod env vars live:**
  - Vercel (`kwakhare5s-projects/recall`): `RECALL_API_KEY` (Secret, `Production, Preview`).
  - Render (`recall-backend`, `srv-dcns7gfb9u1s73d3pho0`): `RECALL_API_KEY`, `AUTH_REQUIRED_FOR_READS=true`, `PROPOSAL_SIGNING_SECRET`, `TRUST_PROXY_HOPS=1`, `MODEL_PRICING_JSON` (`gemini-3.5-flash-lite`, `gemini-2.5-flash-lite`, `llama-3.3-70b-versatile`).
- **Wave 3 accuracy flags remain OFF by default** (`EXTRACT_CONTEXT_WINDOW=0`, `ENABLE_QUOTE_REPAIR=false`, `ENABLE_HYBRID_RRF=false`, `FRONTIER_MODEL` unset).

## Remaining work

### Not blocked (optional housekeeping)
1. **Eval v2 draft review:** review drafted `eval/data/v2/labels/*.json` and `eval/data/v2/cards.json` and promote `review_status` from `"draft"` to `"verified"` when ready for official scoring.
2. **Untracked `.scratch/` remaining:** `recall-v2-hardening/` (Tickets `08`/`13`), `verify/`, and the 4 eval helper scripts (`check_status_and_quota.py`, `embed_cache.json`, `make_split.py`, `run_ablations_cached.py`). (`wave4-safety-and-polish/` deleted.)

### Blocked on Gemini API quota reset
1. **Ticket `08`:** clean `23/23` `train` baseline + single-lever ablations for Wave 3 flags.
2. **Ticket `13`:** `held_out` + `FRONTIER_MODEL` ceiling eval, multi-target `fact_kills` gate, and update `/` eval table.
3. **Flip Wave 3 accuracy flags ON** only after Ticket `13` `held_out` proof passes.

### Post-v1 / out of scope
- **User accounts / teams / permissions / encrypted key vault:** out of scope for v1 (`PRD.md`, `ADR 0006`).
- **BYOK status (`ADR 0006`):** self-host env vars (`CHAT_API_URL`, `EXTRACTION_MODEL`, `JUDGMENT_MODEL`, `RECALL_API_KEY`, `MODEL_PRICING_JSON`) work today, and `facts` + `embedding_cache` tag `(embedding_model, embedding_dim)`. Deferred post-v1: stateless per-request BYOK headers, `/app` key/model drawer, non-Gemini embed providers (`backend/app/judge/embeddings.py` is Gemini-only), and a per-**Card** `embedding_model` lock column on `cards`.
- **Optional cleanup after Tickets `08`/`13` finish:** delete `.scratch/embed_cache.json` (`49.8 MB`, keep until evals finish to save Gemini embed quota) and partial `eval/results/ablation-train-j065-base/` (`191.5 KB`).
- **Optional future splits (only if touched again):** `backend/app/api/facts.py` (`771` lines), `backend/app/ingest/workflow.py` (`729` lines), `backend/app/judge/lookup.py` (`669` lines), and `backend/tests/test_api_ingest_commit.py` (`1675` lines).
- Other post-v1 items: distributed Redis rate limiting, delete-card endpoint, SSE worker cancellation on disconnect, live Slack/email sync, GitHub/Notion writeback, and fact merging.
