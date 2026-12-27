# Handoff — Recall

## Current state (2026-12-27 night)
- Repo: `d:\recall` (`origin` → `https://github.com/kwakhare5/recall.git`, branch `main`).
- **All systems connected & live (`8c83854`):**
  - GitHub (`main`) auto-deploys to **Render** (`recall-backend`, `dep-dcoijoq9lscs73cvdivg`, `live`, `/health` → `{"status":"ok","db":"ok"}`, `/cards/not-a-uuid/live` → `404`) and **Vercel** (`recall`, `dpl_AQLsZRzGy6gpQgFyReiiCqo6Jbwg`, `READY`, `https://recal1.vercel.app`).
- **Phase 5.1 complete (`8c83854`):**
  - Read-only `GET /cards/{id}/live` (`live` facts, grouped `conflicts`, `evidenceQuote`, `sourceId`, `sourceUrl`, `lastUpdated`; `?lane=`, `?include_dead=true`; `404` on invalid/missing IDs).
  - Read-only stdio **MCP** server (`backend/app/mcp_server.py`, `mcp==2.4.1`, tools: `list_cards`, `get_live_facts`, `get_card` over `RECALL_API_URL`, zero DB creds).
  - Docs/UI updated to **`35–40` threads** and plain **`review`** wording (no `human`/`ai` split labels on eval or `/`; DB `resolved_by` kept).
  - **BYOK** design locked for next phase in `docs/adr/0006-byok-and-per-card-embeddings.md` (deferred; default Groq + Gemini models stay).
- **Tests passing:**
  - Backend: `cd backend; uv run pytest -v` → **`35 passed in 28.78s`** (`test_health.py` fixed for `GEMINI_CHAT_API_KEY`).
  - Eval harness: `cd backend; uv run pytest ..\eval\tests\test_eval_harness.py -v` → **`5 passed in 0.39s`**.
  - Frontend: `cd frontend; npm run lint; npm run build` → **exited `0`**.
- **Phase 4 eval baseline (ZERO tuning done on Recall):**
  - `eval/data/threads/`: **36** frozen real public GitHub threads (`20` pilot + `16` new).
  - `eval/data/labels/`: **20** verified (`355/355` verbatim quotes, commit `9b59af7`) + **16** new drafts (`68` facts, `11` unverified quotes).
  - Cached semantic matcher (`make_embedding_matcher`) added to `eval/scorer.py` (`371+` embeddings cached in `.scratch/embed_cache.json`).
  - **Re-scored 14-thread pilot (semantic):**
    - `pilot-gemini-3.5-flash-lite`: `39/241 (16%)` live kept, `0/241 (0%)` wrong kills, `1/2 (50%)` conflicts, `3/53 (6%)` unverified quotes.
    - `pilot-gemini-3.5-flash-lite-b4`: `108/241 (45%)` live kept, `4/241 (2%)` wrong kills, `1/2 (50%)` conflicts, `19/224 (8%)` unverified quotes.
  - **36-thread `cheap` vs. `Recall` baseline (`gemini-3.5-flash-lite`, zero tuning):**
    - Stopped at thread 27 due to Gemini free-tier daily `429` quota. Checkpoints saved in `eval/results/baseline-36-gemini-3.5-flash-lite/` (`36/36` `cheap` done, `23/36` `Recall` done).
    - **23 matched threads (semantic):**
      - `cheap` (1 prompt): `22/256 (9%)` live kept, `1/256 (0%)` wrong kills, `37` facts (`37/37` unverified — no verifier).
      - `Recall` (existing system): **`134/256 (52%)` live kept**, **`5/256 (2%)` wrong kills**, **`23/311 (7%)` unverified quotes** (~6× better live kept than `cheap`).
    - *(Note: `Recall` `astral-sh__uv__issue-7186` returned invalid JSON once — error message says "Groq" due to an old hardcoded string in `backend/app/extract/client.py:92`, though every call actually went to `gemini-3.5-flash-lite`.)*

## Next steps (when Gemini daily quota resets)
1. Resume `.scratch/run_36_baseline.py` to finish the remaining **13 `Recall` threads** (plus retry `astral-sh__uv__issue-7186`), then re-run `.scratch/score_partial.py` (or full scorer) for all 36 matched threads.
2. Clean the **11 unverified quotes** in the **16 new** draft label files and mark them `review_status: "verified"`.
3. Update `/` (`frontend/src/app/page.tsx`) with the final 36-thread baseline numbers (**Phase 5.2**).
4. **Next separate phase:** Tuning/improvements (raise live coverage above `52%`, fix hardcoded `"Groq"` error string in `client.py:92`) + **BYOK** (`docs/adr/0006-byok-and-per-card-embeddings.md`), then re-test against the frozen 36-thread answer key to compare before/after.
5. **Security housekeeping:** rotate `GEMINI_CHAT_API_KEY` in Google AI Studio (previously pasted in chat) and update `backend/.env` + Render.
