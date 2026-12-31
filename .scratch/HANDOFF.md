# Handoff — Recall

## Current state (2026-12-31, paused after hitting Gemini daily free-tier RPD)
- `main` (`origin/main`): **`7407cdc`** — Stage 1 hardening merged & pushed (`63` backend + `14` eval tests passing, frontend lint & build green).
- Active branch: **`feat/recall-eval-and-tuning`** — Ticket `08` done (`25f5b39`, `46` verified threads, `593` facts, balanced `train`/`held_out` split) + PRD §5 extraction prompt update in `backend/app/extract/client.py` (`test_extract.py`: `13 passed`).

## Proven findings today (zero guessing, strictly `train`-only)
1. **Embedding `task_type` probe (`train`, `n=25` pos vs `n=634` same-thread live):**
   - `task_type=None`: `min_pos=0.670`, same-thread live `>= min_pos`: **`42.1%`**. At `thr=0.65`: `25/25 (100%)` pos recall, drops **`51%`** of noise.
   - `task_type="SEMANTIC_SIMILARITY"`: `min_pos=0.782`, same-thread live `>= min_pos`: **`57.4%`** (worse — **rejected**).
2. **Batch size probe (`train`, 4 threads, semantic `0.78`):**
   - `b6`: `matched=23/59 (39%)`, `extra=20`, `unv=7/43 (16%)`
   - `b4`: `matched=22/59 (37%)`, `extra=27`, `unv=10/49 (20%)`
   - `b2`: **`matched=26/59 (44%)`**, `extra=31`, **`unv=3/57 (5%)`** (winner!)
3. **PRD §5 claim wording lever (`train`, 4 threads, `b2`, semantic `0.78`):**
   - old prompt (`"decisions"`): `matched=26/59 (44%)`, `extra=31`, `unv=3/57 (5%)`
   - PRD §5 prompt (`"claims"`): **`matched=33/59 (56%)` (+12%)**, `extra=32`, `unv=8/65 (12%)` (applied to `backend/app/extract/client.py`).
4. **General `[bot]` filter (Lever B) — REJECTED by data:**
   - Across all `46` verified threads, **`55` gold facts** are authored by `[bot]` accounts (including fix notices from `@github-actions[bot]` and code reviews from `@vercel[bot]`, `@robin-agent[bot]`, `@corridor-security[bot]`). Blindly dropping `user.type == "Bot"` would destroy real decisions/fixes.
5. **Cached `train` extraction complete (`eval/results/cached-extract-46-v2/extracted.json`):**
   - **`23/23` `train` threads** extracted cleanly (`342` candidates, zero retries/errors, `b2`, PRD §5 prompt).
6. **Judgment ablation `ablation-train-j065-base` (`16/23` `train` threads done before Gemini daily RPD `429`):**
   - Scored apples-to-apples (`semantic-0.78`, `eval/results/ablation-train-j065-base/`):
     - ALL 16 `train`: `cheap` `12/185 (6%)` live kept vs `recall` **`82/185 (44%)`**, `2/185 (1%)` wrong kills, `2/10 (20%)` dead caught, `10/98 (10%)` false conflicts, `12/244 (5%)` unverified quotes, `208,851 / 40,190` tokens.
     - 4 NEW independent `train`: `cheap` `5/62 (8%)` vs `recall` **`25/62 (40%)`**, **`0/62 (0%)` wrong kills**, `0/6` dead caught, `3/30 (10%)` false conflicts, `4/50 (8%)` unverified.
     - 12 OLD overlap (`old_b4_035` vs `new_b2_prd_065`): **`dead caught` doubled `1/4 (25%)` → `2/4 (50%)`**, `wrong kills` flat `2/123 (2%)`, `unverified` `5% → 4%`, `false conflicts` flat `10% → 10%` (because `judge_fact` still lacks `evidence_quote` + `message_kind`!).
   - Root cause of remaining false conflicts: `judge_fact` lacked `evidence_quote` / `message_kind` and misread scope differences as clashes (pulling innocent older facts into `conflict`).
   - Root cause of missed dead facts: `6/10` were `UNMATCHED` (not extracted / paraphrased differently).

## Applied in code on `feat/speed-accuracy-slim` (pending `held_out` verification)
- Batched Gemini embeddings (`:batchEmbedContents`, <=100 per HTTP call) + parallel GitHub PR fetches (3 workers).
- `EXTRACTION_BATCH_SIZE` default `2` (keeping `[bot]` fix/review messages) — **pending `held_out` verification**.
- `DEFAULT_SIMILARITY_THRESHOLD = 0.65` + derived `message_kind` and `evidence_quote` sent to `judge_fact` (no DB migration) — **pending `held_out` verification**.
- Dependency-aware parallel judging (disjoint cosine + DB neighbor + conflict-group components; paced serial when `min_chat_interval_s > 0`), single closed DB read before judge LLM calls, batched `commit_accepted_proposals` reads, and `_accepts_kwarg` removed.
- Frontend trimmed dead `mock-data.ts` entries, dropped unread `reusedSource` state in `add-thread-view.tsx`, and skipped redundant `GET /cards/:id` after `createCard` / cross-card `commitProposals`.
- Fixed review findings: per-chunk pacing via `before_call=_pace_chat` inside `extract_facts`, sanitized SVG marker IDs in `lineage-view.tsx`, and synced `ARCHITECTURE.md` Key flows.
- Verification: `cd backend; uv run pytest -v` → `95 passed in 24.66s` (then `test_extract.py` + `test_api_ingest_commit.py`: `22 passed in 0.47s`, `17 passed` in earlier combined run); `pytest eval\tests -v` → `14 passed in 0.54s`; `cd frontend; npm run lint; npm run build` → passed with 0 errors.

## Resume after Gemini daily quota reset (in order)
1. Finish last `7/23` threads of `ablation-train-j065-base`:
   `d:\recall\backend\.venv\Scripts\python.exe d:\recall\.scratch\run_ablations_cached.py --phase judge --split train --run-id ablation-train-j065-base --min-similarity 0.65 --chat-interval 4.2`
2. Run **Lever A (`--use-context-judge`)** on the exact same cached `23` `train` candidates:
   `d:\recall\backend\.venv\Scripts\python.exe d:\recall\.scratch\run_ablations_cached.py --phase judge --split train --run-id ablation-train-j065-ctx --min-similarity 0.65 --use-context-judge --chat-interval 4.2`
3. Extract `held_out` (`23` threads, once) and run the **winning** config on `held_out` (`--phase extract --split held_out`, then `--phase judge --split held_out`).
4. Ticket `11`: Run `frontier` ceiling (`gemini-2.5-pro` / `gemini-3.1-pro-preview`) on same `46` threads (confirming `cheap` is already `46/46` done in `stage1-rebaseline-46`), evaluate multi-target gate on `held_out`, update `/` with final verified 3-setup table, and verify/adjust the already-applied `DEFAULT_SIMILARITY_THRESHOLD=0.65`, `EXTRACTION_BATCH_SIZE=2`, and `evidence_quote`/`message_kind` judge context defaults on `held_out`.
