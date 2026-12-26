# Handoff — Recall

## Current state
- Repo: `d:\recall` (`origin` → `https://github.com/kwakhare5/recall.git`, branch `main`).
- **Phase 1 complete:** Next.js frontend in `frontend/` (`/` landing page, `/app` workspace with mock data). `npm run lint` and `npm run build` passed.
- **Phase 2 complete:** FastAPI backend core in `backend/` with `uv`, config guard, `GET /health` (`SELECT 1` → `200`/`503`), Neon Postgres + `pgvector` schema (`0001_initial.sql`, `prepare_threshold=None`, `uuid` PKs, partial `UNIQUE(card_id, url)`, evidence offset `CHECK`), idempotent GitHub REST fetcher (all 4 PR endpoints, pagination, prefixed IDs) + raw text ingest, Groq extraction client, and verbatim **Evidence Span** verifier.
  - Verification: `cd backend; uv run pytest -v` → `16 passed, 1 warning in 10.49s` (live Neon Postgres + `pgvector` verified).
- **Providers & env (`backend/.env`, gitignored):**
  - Switched from OpenRouter to **Groq** (`GROQ_API_KEY`, `EXTRACTION_MODEL=openai/gpt-oss-120b` — beat `qwen/qwen3.8-27b` live at `1.56s`, `3/3 VERIFIED`, zero future-leakage) + **Google Gemini** (`GEMINI_API_KEY`, `gemini-embedding-001` verified live HTTP `200` at `1536` dims).
  - Keys present: `DATABASE_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `GITHUB_TOKEN`, `EXTRACTION_MODEL`, `NEXT_PUBLIC_API_URL`.
  - Reminder: rotate pasted API keys before deploying.
- **Docs updated:** `AGENTS.md`, `ARCHITECTURE.md`, `TASKS.md`, `docs/adr/0003-openrouter-single-provider.md` (marked superseded), `backend/.env.example`, `.scratch/backend-core/`.

## Next step (in new chat)
- Run `/grill-with-docs` for **Phase 3 — Judgment engine & frontend wiring** (`3.1` Gemini `gemini-embedding-001` embeddings + `pgvector` lookup inside same **Card**, `3.2` `kill` / `confirm` / `conflict` / `unrelated` rules via Groq, `3.3` wire REST endpoints `GET/POST /cards`, `GET /cards/{id}`, `POST /cards/{id}/ingest`, `POST /cards/{id}/commit`, `POST /conflicts/{group_id}/resolve` to `/app`).
