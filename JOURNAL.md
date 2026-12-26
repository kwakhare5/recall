# JOURNAL.md — Work & Evidence Log

Chronological record of meaningful engineering changes and verification evidence. Record facts, not marketing copy.

- **Default (`AGENTS.md`):** Append a compact **4-line card** (`Problem`, `Change`, `Proof`, date heading) after meaningful changes.
- **When using `build-in-public` (`library/seo-and-marketing/build-in-public`):** Use the extended work-card fields (`Still broken / unproven`, `Metric context`, `Engineering references`) when capturing rich proof for public updates.

---

## 2026-12-25 — Phase 1 frontend, landing page, and domain docs
- **Problem:** Recall started with a B2B distributor PRD, scattered screenshots, and a static HTML landing page using `Inter Tight`.
- **Change:** Pivoted to startup/engineering decision memory, wrote `GLOSSARY.md`, `DESIGN.md` (`Figtree`, lowercase UI labels with original capitalization for proper nouns), and ADRs `0001`–`0005`. Scaffolded Next.js `frontend/` with `/` landing page and `/app` interactive UI (mock data), and removed old screenshots and `recall-site/`.
- **Proof:** `cd frontend; npm run build` exited 0 (`/` and `/app` statically prerendered, TypeScript clean). Lint and visual browser check not run.

## 2026-12-26 — Phase 3 judgment engine, API wiring, and deployment
- **Problem:** Recall had extraction and DB ingest (Phase 2), but no **Judgment** engine, no REST API routes, mock data in `/app`, and no hosted backend.
- **Change:** Built Gemini embeddings + Card-scoped `pgvector` lookup (`backend/app/judge/`), conservative Groq judgment engine (`unsure → Conflict`), FastAPI routes (`GET/POST /cards`, `GET /cards/{id}`, `POST /cards/{id}/ingest`, `POST /cards/{id}/commit`, `POST /conflicts/{group_id}/resolve`), and wired `/app` (`frontend/src/lib/api.ts`) to the live API. Deployed `recall-backend` to Render (`https://recall-backend-6qej.onrender.com`, `uvicorn` factory start command), connected Vercel (`https://recal1.vercel.app`) via `NEXT_PUBLIC_API_URL`, and added the Vercel origin to `CORS_ORIGINS`.
- **Proof:** `cd backend; uv run pytest -v` → `31 passed, 1 warning in 20.26s`; `cd frontend; npm run lint; npm run build` passed; `GET https://recall-backend-6qej.onrender.com/health` → `200 {"status":"ok","db":"ok"}`; Vercel redeploy `dpl_9vPaNWboRTvTtZCW1McvtRWy1U4V` triggered.

## 2026-12-26 — Phase 4 eval harness & partial pilot prep (incomplete)
- **Problem:** Recall needed an isolated benchmark harness to prove **Live** facts kept vs. wrongly killed on real public GitHub threads without polluting Neon Postgres.
- **Change:** Built `eval/` (fetcher, answer-key validator/drafter, in-memory cosine similarity replay runner, scorer + Markdown reports, offline tests). Added `GITHUB_TOKEN` locally and froze 20 real public GitHub threads (`eval/data/threads/`). Drafted 14/20 answer keys (`258` facts, `242` verbatim-verified = `93.8%`) using header-paced `openai/gpt-oss-120b`, then applied an AI-reviewed pass marking `11` dead + `6` conflict labels (all kept `review_status: "draft"`). Fixed `ARCHITECTURE.md` (`OPENROUTER_API_KEY` → `GROQ_API_KEY`/`GEMINI_API_KEY`) and restored `frontend/README.md`.
- **Proof:** `cd backend; uv run pytest ..\eval\tests\test_eval_harness.py -v` → `4 passed in 0.48s`; `python -m eval.answer_key validate --include-drafts` → `0 verified, 14 draft, 0 invalid (14 loaded)`.
- **Still unfinished:** 6/20 pilot draft answer keys not drafted (stopped due to Groq free-tier TPM wait times); human verification of labels not done; Step 3 live benchmark run (scores) not run yet; 100-thread expansion and Phase 5 (`GET /cards/{id}/live` + deploy) not started.
