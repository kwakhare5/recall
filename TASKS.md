# TASKS.md — Project Phases & Checklist

The whole project broken into 5 ordered phases. Work through one phase at a time and verify each item before checking it off.

---

## Current Phase
**Waves 1–4 complete on `main` (deployed to Vercel + Render, prod auth lock live)** — All zero-LLM code, Wave 4 safety/search/post-commit/SSE/observability/E2E, migration `0004_ingest_runs.sql`, live auth/pricing env vars, `177/177` backend tests, and Eval v2 draft labels (`24` threads + `7` multi-thread **Card** cases) are done. Only **Gemini API quota reset** work remains (Tickets `08`/`13`, accuracy flags, `/` eval table update).

---

## Phase 1 — Frontend & docs *(done)*
- [x] Landing page (`/`), interactive workspace (`/app` with mock data), `GLOSSARY.md`, `DESIGN.md`, and ADRs `0001`–`0005`.
  - _Verification:_ `cd frontend; npm run lint; npm run build` passed (commit `2b9a730`).

## Phase 2 — Backend core & Neon DB *(done)*
- [x] **2.1 Scaffold:** `backend/` with `uv`, config loader (fails loud on missing env), `GET /health`, and `pytest`.
- [x] **2.2 Database:** Neon Postgres + `pgvector` schema (`cards`, `sources`, `source_messages`, `facts` with `vector(1536)`) and numbered SQL migration runner.
- [x] **2.3 Ingest:** Idempotent GitHub REST fetcher (`source_url` + `external_message_id` dedup) and raw text **Source** ingest.
- [x] **2.4 Extract & verify:** Groq extraction client (env-only `EXTRACTION_MODEL`, no hardcoded default) and verbatim **Evidence Span** offset verifier (`source_message.body`, `unverified` on miss).
  - _Verification:_ `cd backend; uv run pytest -v` → `16 passed, 1 warning in 8.76s` (live Neon Postgres + `pgvector` verified).

## Phase 3 — Judgment engine & frontend wiring *(done)*
- [x] **3.1 Embeddings & lookup:** Gemini embeddings (`gemini-embedding-001`, `1536` dims) + `pgvector` nearest-neighbor search scoped to the same **Card**.
- [x] **3.2 Judgment:** `kill` / `confirm` / `conflict` / `unrelated` rules (never guess; unsure → **Conflict** showing both).
- [x] **3.3 Wire API & UI:** `GET /cards`, `POST /cards`, `GET /cards/{id}`, `POST /cards/{id}/ingest`, `POST /cards/{id}/commit`, `POST /conflicts/{group_id}/resolve` connected to `/app` (replacing mock data).
  - _Verification:_ `cd backend; uv run pytest -v` → `31 passed, 1 warning in 20.26s`; `cd frontend; npm run lint; npm run build` passed.

## Phase 4 — Public GitHub eval (proof) *(in progress)*
- [x] **4.1 Pilot set (verified):** Collected 20 real public GitHub issue/PR threads (`eval/data/threads/`), fixed all 19 quote formatting mismatches, and verified **20/20** answer keys (`355/355` = `100%` verbatim-verified, `0` validation errors, commit `9b59af7`).
- [x] **4.1b Review spot-check:** Pilot set verified (`20 verified, 0 draft, 0 invalid`).
- [x] **4.2 Full set & held-out split:** Expanded to **36 frozen threads**, fixed all `11` draft quote mismatches, and verified **36/36** answer keys (`423/423` verbatim quotes, `0` validation errors).
- [x] **4.3 Benchmark:** Completed **36-thread baseline (`cheap` vs. `Recall`, `gemini-3.5-flash-lite`, zero tuning)**. On **34 matched threads** (semantic; `2` Recall threads returned invalid JSON): `cheap` `36/375 (10%)` live kept / `1/375 (0%)` wrong kills / `55/55 (100%)` unverified quotes; `Recall` **`230/375 (61%)` live kept / `9/375 (2%)` wrong kills / `33/456 (7%)` unverified quotes**.

## Phase 6 — v2 Hardening, Eval v2 & Accuracy *(shipped on `main`; quota-gated evals remaining)*
- [x] **Waves 1–2 (Tickets `01`–`07` + `code-review` fixes):** correctness, `409` guards, inline proof offsets & GitHub deep-links, full lineage SVG arrowheads, replacement-chain timeline, eval parity + Hungarian matcher, workflow split, keep-alive HTTP, gzip/`ETag`, bulk `UNNEST` + `pgvector` HNSW guard, server-filled `author`/`date`, cache-first embeds, batched judge.
- [x] **Ticket `09` & `10`:** `0003_accuracy_and_cache.sql` live on Neon, DB embedding cache wired into API + workflow + direct `commit_accepted_proposals`, GitHub `/pulls/{n}`/`ETag`/`304`/`since` conditional GETs, versioned edit snapshots (`:edit:<hash8>` preserving old proof offsets), and real 2-connection Neon race test.
- [x] **Targeted `prune-tests` (`2b8e3c5`):** replaced the 5 `_FakeCursor` tests in `backend/tests/test_api_ingest_commit.py` with real rolled-back Neon Postgres tests.
- [x] **Eval v2 draft corpus + labels (`e2534cb`, `84a5957`):** fetched and drafted 24 longer threads (`531/531` verbatim-verified facts: `395` live / `105` dead / `31` conflict, `0` validation errors) + 7 multi-thread **Card** cases (`11` verified `cross_thread_links` in `eval/data/v2/cards.json`); kept `review_status: "draft"`.
- [x] **Wave 4 shipped & prod auth/pricing live (`6ceca86`, `0a4914d`):** shared `RECALL_API_KEY` + Next.js `/api/recall/[...path]` proxy, `AUTH_REQUIRED_FOR_READS=true`, bounded sliding-window rate limiter (`TRUST_PROXY_HOPS=1`), HMAC `PROPOSAL_SIGNING_SECRET`, `GET /search`, append-only manual kill/edit/undo + `LATERAL` `canUndo`, SSE ingest stream, JSON logs + `Server-Timing` + `MODEL_PRICING_JSON` + migration `0004_ingest_runs.sql`, TanStack Query + URL sync, and Playwright E2E. Deleted merged `.scratch/wave4-safety-and-polish/`.
  - _Verification:_ backend `177 passed in 142.51s`; Eval v2 `Validated: 0 verified, 24 draft, 0 invalid (24 loaded)`; prod Render `/health` `200`, direct unauth `/search?q=` and `/cards` `401`, Vercel `/api/recall/cards` and `/api/recall/search?q=` `200` (`Server-Timing`), `/` and `/app` `200`.
- [ ] **Quota-gated (wait for Gemini API quota reset):** Ticket `08` clean `train` baseline + single-lever ablations; Ticket `13` `held_out` + frontier ceiling, multi-target `fact_kills` gate, flip winning Wave 3 flags ON, and update `/` table.
