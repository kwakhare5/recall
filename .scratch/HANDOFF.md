# Handoff — Recall

## Current state (2026-12-26)
- Repo: `d:\recall` (`origin` → `https://github.com/kwakhare5/recall.git`, branch `main`).
- **Phase 1–3 complete:** Next.js frontend (`/` and `/app`), FastAPI backend (`backend/`), Neon Postgres + `pgvector` schema, idempotent GitHub REST fetcher, Groq extraction (`openai/gpt-oss-120b`) + Gemini embeddings (`gemini-embedding-001`, `1536` dims), judgment engine, and wired API/UI (commit `742817d`).
- **Phase 4 in progress (not complete):**
  - Spec & tickets written under `.scratch/public-github-eval/`.
  - Harness built & committed (`5e81af0`) under `eval/`: `schemas.py`, `fetch_threads.py`, `answer_key.py`, `runner.py`, `scorer.py`, `tests/test_eval_harness.py` (`4 passed in 0.48s`).
  - `GITHUB_TOKEN` added to `backend/.env` (gitignored); `eval/fetch_threads.py` updated to load `backend/.env`.
  - **20 / 20** real public GitHub threads frozen under `eval/data/threads/` (from `eval/data/pilot_urls.txt`).
  - **14 / 20** draft answer keys saved under `eval/data/labels/` (`258` facts, `242` verbatim-verified = `93.8%`, `0 invalid`). AI-reviewed pass marked `11 dead` + `6 conflict` (2 groups) across 7 threads; all remain `review_status: "draft"`.
  - **Not done yet:** remaining 6/20 drafts (stopped due to Groq free-tier TPM pacing ~50s/call), human spot-check/verification, actual Step 3 benchmark run (no scores generated yet), 100-thread expansion, and frontier model baseline key.
- **Known code note:** `backend/app/api/ingest.py` does not compare same-batch extracted facts against each other yet (only against older DB facts).

## Next steps
- Option A: Finish the last 6 pilot drafts and run the real benchmark (`eval/runner.py` + `eval/scorer.py`) — ideally with a higher-limit/paid Groq key or small 3–5 thread smoke test on the free tier.
- Option B: Build Phase 5.1 — read-only `GET /cards/{id}/live` endpoint (optional MCP tool) for AI coding agents.
