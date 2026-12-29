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

## 2026-12-27 — Phase 5 agent API, read-only MCP, and 23-thread baseline comparison
- **Problem:** Recall needed read-only agent access (`GET /cards/{id}/live` + MCP), clean `review` wording with `35–40` thread target, verified pilot labels, and a real apples-to-apples `cheap` vs. `Recall` baseline.
- **Change:** Shipped `GET /cards/{id}/live` (`?lane=`, `?include_dead=true`) and read-only stdio MCP (`backend/app/mcp_server.py`, `mcp==2.4.1`), wrote `docs/adr/0006-byok-and-per-card-embeddings.md` (BYOK deferred), fixed `test_health.py` for `GEMINI_CHAT_API_KEY`, changed `100` → `35–40` threads and dropped `human`/`ai` review split labels on `/` and eval notes. Added cached semantic matcher (`eval/scorer.py`), verified all 20 pilot answer keys (`355/355` verbatim quotes, commit `9b59af7`), fetched 16 more threads (`36` total), and ran `cheap` vs. `Recall` baseline on `gemini-3.5-flash-lite` (stopped at thread 27 on free-tier `429`; scored 23 matched threads).
- **Proof:** Backend `uv run pytest -v` → `35 passed in 28.78s`; eval `5 passed in 0.39s`; frontend `npm run lint; npm run build` exited `0`; Render `dep-dcoijoq9lscs73cvdivg` live (`/health` `ok`, `/cards/not-a-uuid/live` `404`); Vercel `dpl_AQLsZRzGy6gpQgFyReiiCqo6Jbwg` ready. On 23 matched threads (semantic scorer, `eval/results/baseline-36-gemini-3.5-flash-lite/summary.md`): `cheap` `22/256 (9%)` live kept, `1/256 (0%)` wrong kills, `37` facts; `Recall` `134/256 (52%)` live kept, `5/256 (2%)` wrong kills, `23/311 (7%)` unverified quotes.
- **Still unfinished:** 13 remaining threads for `Recall` (free-tier `429`), verifying 16 new draft labels (`11` unverified quotes), publishing final numbers on `/`, and the next phase (tuning + BYOK).

## 2026-12-29 — Phase 4 & 5 complete: 36/36 verified answer keys, 34-thread baseline, proof on `/`
- **Problem:** 16 new draft answer keys had 11 unverified quotes, 13 `Recall` eval threads remained incomplete after the free-tier `429`, and `/` still showed placeholder eval copy.
- **Change:** Fixed all 11 quote/source-ID mismatches and verified all 36 answer keys (`423/423` verbatim quotes, `0` validation errors). Resumed `.scratch/run_36_baseline.py` to finish the remaining 13 `Recall` threads (`gemini-3.5-flash-lite`, zero tuning), scored all 34 matched threads apples-to-apples (semantic matcher), replaced placeholder copy on `frontend/src/app/page.tsx` with the real table, and updated `TASKS.md` and `.scratch/HANDOFF.md`.
- **Proof:** `eval/results/baseline-36-gemini-3.5-flash-lite/summary.md` (34 matched threads): `cheap` `36/375 (10%)` live kept, `1/375 (0%)` wrong kills, `0/1 (0%)` conflicts caught, `55/55 (100%)` unverified quotes; `Recall` `230/375 (61%)` live kept, `9/375 (2%)` wrong kills, `0/1 (0%)` conflicts caught, `33/456 (7%)` unverified quotes (`failures.md` Recall breakdown: `136` missed_live, `33` unverified_evidence, `9` wrong_kill, `1` missed_conflict). `cd frontend; npm run lint; npm run build` exited `0` (5 static pages). Commits: `e8f021e` + journal entry.
- **Still broken / unproven:** 2/36 `Recall` threads failed with `Chat API returned invalid fact JSON` (`astral-sh__uv__issue-7186`, `vercel__next.js__issue-96259`); conflict coverage is untested at scale (only 1 conflict group in the 34 matched threads, missed); `Recall` latency averaged `75.80s`/thread vs `3.62s` for `cheap`; `GEMINI_CHAT_API_KEY` rotation still pending; tuning + BYOK deferred to next phase.
