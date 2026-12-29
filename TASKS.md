# TASKS.md — Project Phases & Checklist

The whole project broken into 5 ordered phases. Work through one phase at a time and verify each item before checking it off.

---

## Current Phase
**Phase 4 & 5 (in progress)** — Phases 1–3 complete; `36` threads frozen (`23/36` baseline scored), read-only `GET /cards/{id}/live` + MCP live.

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
- [~] **4.2 Full set & held-out split:** Expanded to **36 frozen threads** (`20` verified + `16` newly fetched and drafted; `11` unverified quotes left in the 16 new drafts).
- [~] **4.3 Benchmark:** Added cached semantic matcher (`eval/scorer.py`). Re-scored 14-thread pilot (`b4`: `108/241` = `45%` live kept, `4/241` = `2%` wrong kills, `1/2` conflicts caught). Ran **36-thread baseline (`cheap` vs. `Recall`, `gemini-3.5-flash-lite`)**; hit Gemini daily `429` at thread 27. On **23 matched threads** (semantic): `cheap` `22/256 (9%)` live kept / `1/256 (0%)` wrong kills / `37` facts; `Recall` **`134/256 (52%)` live kept / `5/256 (2%)` wrong kills / `23/311 (7%)` unverified quotes**. Still to do: finish remaining 13 `Recall` threads after quota reset, verify 16 new drafts, and publish numbers on `/`.

## Phase 5 — Agent API & launch polish *(in progress)*
- [x] **5.1 Agent endpoint & MCP:** Read-only `GET /cards/{id}/live` (`?lane=`, `?include_dead=true`, `live` + `conflicts` + source proof) and thin stdio **MCP** server (`list_cards`, `get_live_facts`, `get_card` over `RECALL_API_URL`).
- [ ] **5.2 Publish proof:** Replace preview numbers on `/` with real 35–40 thread eval numbers (plain `review` wording, no `human`/`ai` split labels) and deploy.
