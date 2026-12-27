# TASKS.md — Project Phases & Checklist

The whole project broken into 5 ordered phases. Work through one phase at a time and verify each item before checking it off.

---

## Current Phase
**Phase 4 — Public GitHub eval (proof)** (Phase 3 complete: `.scratch/judgment-and-wiring/`).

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
- [x] **4.1 Pilot set (drafts):** Collected 20 real public GitHub issue/PR threads (`eval/data/threads/`) and generated **20/20** draft answer keys (`355` facts, `336/355` = `94.6%` verbatim-verified, `0` validation errors).
- [ ] **4.1b Review spot-check:** Review/verify pilot drafts (`review_status: "verified"`), including unverified quotes.
- [ ] **4.2 Full set & held-out split:** Expand to 35–40 labeled threads, keeping unseen threads as a held-out test set.
- [ ] **4.3 Benchmark:** Ran initial 14-thread `gemini-3.5-flash-lite` pilot (`b4`: `29%` live kept by token-overlap, `1%` false kills, `92%` verbatim verified, `0/2` conflicts caught). Still to do: semantic matcher, same-batch conflict detection, and cheap vs. frontier vs. Recall comparison on verified/held-out data.

## Phase 5 — Agent API & launch polish *(in progress)*
- [x] **5.1 Agent endpoint & MCP:** Read-only `GET /cards/{id}/live` (`?lane=`, `?include_dead=true`, `live` + `conflicts` + source proof) and thin stdio **MCP** server (`list_cards`, `get_live_facts`, `get_card` over `RECALL_API_URL`).
- [ ] **5.2 Publish proof:** Replace preview numbers on `/` with real 35–40 thread eval numbers (plain `review` wording, no `human`/`ai` split labels) and deploy.
