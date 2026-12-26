# Phase 3 Spec — Judgment Engine & Frontend Wiring

**Status:** ready-for-agent

## Problem Statement

Recall can now store **Sources** and `source_messages` in Neon Postgres (`pgvector`) and extract atomic **Facts** with server-verified **Evidence Spans**, but it cannot yet compare a new **Fact** against existing **Facts** in the same **Card** to decide whether it replaces, confirms, conflicts with, or is unrelated to what was already decided. Meanwhile, the `/app` UI still runs on hardcoded mock data, so a user cannot create a real **Card**, paste a thread or GitHub URL, review real **Judgments**, save **Facts**, or resolve **Conflicts** end-to-end.

## Solution

Add a conservative **Judgment** engine powered by Gemini embeddings (`gemini-embedding-001`) + `pgvector` similarity lookup + Groq judgment calls, expose REST endpoints matching the frontend contract, and wire `/app` to the real FastAPI backend. Unsure calls always become **Conflict** showing both **Facts** until a human picks the winner, protecting Recall's core metric (**live facts wrongly killed**).

## User Stories

1. As a team member, I want to create a new **Card** for a project or topic, so that I can collect **Sources** and **Facts** under one view.
2. As a team member, I want to open an empty `/app` against a fresh database and see a clear empty state with a `new card` action, so that fake demo data is never mixed into my real decisions.
3. As a team member, I want to paste raw text (call note, Slack, email) or a public GitHub issue/PR URL into a **Card** and get proposed atomic **Facts**, so that I do not have to manually write decision logs.
4. As a team member, I want every new **Fact** checked against all existing **Live** and **Conflict** **Facts** in the same **Card** (regardless of **Lane** label), so that renaming a label (e.g. `"auth"` vs `"login"`) cannot hide a real clash.
5. As a team member, I want **Dead** **Facts** excluded from similarity lookup, so that already-replaced decisions do not trigger fake re-kills.
6. As a team member, I want Recall to skip the LLM judgment call and mark a new **Fact** `unrelated` when no existing **Fact** in the **Card** is similar enough, so that cost and latency stay low.
7. As a team member, I want Recall to mark ambiguous clashes as **Conflict** instead of guessing, so that a **Live** decision is never wrongly killed.
8. As a team member, I want to review every proposed **Fact** and its **Judgment** (`kill`, `confirm`, `conflict`, `unrelated`) before saving, so that I stay in control of what enters the **Card**.
9. As a team member, I want to toggle **keep both** on a proposed `kill` when two claims are actually compatible, so that both **Facts** stay **Live** without creating a **Conflict** group.
10. As a team member, I want saved **Conflicts** to share a conflict group id so that both clashing **Facts** appear side by side until resolved.
11. As a team member, I want to resolve a **Conflict** by picking the winning **Fact**, marking it **Live** and the loser **Dead** with `killed_by_fact_id`, `killed_at`, and `resolved_by = human`, so that full decision history is preserved.
12. As a team member, I want every **Evidence Span** re-verified server-side against its stored `source_message.body` on commit, so that client tampering can never forge verified offsets.
13. As a team member, I want a **Card**'s `summary`, `lastUpdated`, and `lastQuote` computed from the newest **Fact** / **Source** in SQL, so that the view is never stale and needs no extra LLM call.
14. As a developer, I want an optional `JUDGMENT_MODEL` env var that falls back to `EXTRACTION_MODEL`, so that Phase 4 can test stronger judgment models without rewriting code.

## Implementation Decisions

- **Embeddings & lookup (`judge` module):**
  - Call Google Gemini embeddings REST API using `GEMINI_API_KEY`, `EMBEDDING_MODEL` (default `gemini-embedding-001`), and `EMBEDDING_DIM` (default `1536` via `outputDimensionality`).
  - Query `pgvector` cosine similarity inside the same **Card** where `status IN ('live', 'conflict')` and `embedding IS NOT NULL`, across all **Lanes**, returning top `k = 5` above cosine similarity threshold `0.35`.
  - If zero candidates match, skip the LLM judgment call and return `judgment = "unrelated"`.
- **Judgment engine (`judge` module):**
  - One Groq chat call per candidate **Fact** (only when lookup returns >= 1 match), using `JUDGMENT_MODEL` env var falling back to `EXTRACTION_MODEL`.
  - Strict JSON output: `judgment` (`kill` | `confirm` | `conflict` | `unrelated`), `target_fact_id` (must be one of the provided candidate IDs when not `unrelated`), and short `reason`.
  - Conservative prompt: `kill` only when the new claim explicitly supersedes the old one; any ambiguity or missing authority returns `conflict`.
  - If the model returns an unknown `target_fact_id` or malformed decision, fail safe to `conflict` (when candidates exist) or raise a clear validation error on malformed JSON.
- **API contract (`api` routes):**
  - `GET /cards` — list all **Cards** with SQL-computed `summary`, `lastUpdated`, `lastQuote`.
  - `POST /cards` — create a **Card** (`name`, optional `subtitle`).
  - `GET /cards/{id}` — full **Card** payload (`card`, `sources`, `facts`) mapped to camelCase JSON matching the frontend contract.
  - `POST /cards/{id}/ingest` — persists `sources` + new `source_messages` (idempotent for GitHub URLs), runs extraction + verbatim **Evidence Span** verification + embedding + **Judgment**, and returns stateless proposals carrying server-verified metadata (`sourceId`, `sourceMessageId`, `date`, `evidenceQuote`, `evidenceStart`, `evidenceEnd`, `evidenceVerified`, `judgment`, `targetFactId`, `targetClaim`, `targetDateLabel`, `reason`).
  - `POST /cards/{id}/commit` — accepts reviewed proposals (`accept`, `keepBoth`, `claim`, `lane`, etc.), re-runs verbatim **Evidence Span** verification server-side against `source_message.body`, embeds/stores the final claim vector, and applies status rules inside one DB transaction:
    - `kill` (`keepBoth = false`): new **Fact** is `live` with `replaces_fact_id = target`; target becomes `dead` with `killed_by_fact_id = new_id`, `killed_at = now()`, `resolved_by = 'ai'`.
    - `kill` (`keepBoth = true`): both stay `live` (no `replaces_fact_id`, no `conflict_group_id`).
    - `conflict`: both new **Fact** and target **Fact** get `status = 'conflict'` sharing a `conflict_group_id` (reusing the target's existing `conflict_group_id` if present).
    - `confirm` / `unrelated`: new **Fact** saved as `live`.
  - `POST /conflicts/{group_id}/resolve` — accepts `winnerFactId`; marks winner `live` (`conflict_group_id = NULL`, `resolved_by = 'human'`) and every other **Fact** in that group `dead` (`conflict_group_id = NULL`, `killed_by_fact_id = winner`, `killed_at = now()`, `resolved_by = 'human'`).
- **Config & docs:**
  - Add optional `judgment_model: str | None = None` (`JUDGMENT_MODEL`) to `Settings`.
  - Mark the superseded OpenRouter ADR as superseded by Groq + Gemini.
- **Frontend wiring:**
  - Add a thin API client using `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`).
  - Replace mock data usage in `/app` with live fetch/mutation calls, including empty state (`new card`), loading states, and visible inline errors.
  - Extend `ProposedFact` with `sourceId`, `sourceMessageId`, `date`, `evidenceStart`, `evidenceEnd`, `evidenceVerified`, and optional `reason`.

## Testing Decisions

- Test external behavior only (never mock project code, databases, or internal helpers). Boundary HTTP fakes (`httpx.MockTransport`) are allowed for Gemini and Groq calls.
- Backend tests run against live Neon Postgres inside rolled-back transactions (matching existing `test_db_schema.py` and `test_ingest.py` patterns):
  - `judge` tests: cosine similarity scoping (`same card`, `live`/`conflict` only, ignores `dead`, ignores `lane`, empty → `unrelated` without LLM call), conservative judgment parsing and invalid-target safeguard.
  - API tests: `GET/POST /cards`, `GET /cards/{id}`, `/ingest` stateless proposals, `/commit` server-side re-verification + `kill`/`keepBoth`/`conflict`/`confirm`/`unrelated` transitions, and `/conflicts/{group_id}/resolve`.
- Frontend verification: `cd frontend; npm run lint; npm run build` plus manual end-to-end check against running backend if started.

## Out of Scope

- Phase 4 public GitHub 100-thread benchmark & dataset.
- Phase 5 read-only agent endpoint (`GET /cards/{id}/live`) and MCP tool.
- "Re-scan" button for previously canceled GitHub imports (remembered as seen in `source_messages` per v1).
- Auto-seeding fake **Cards** into the production/dev database.
- Adding a `pgvector` HNSW/IVFFlat index (sequential scan inside one **Card** is exact and fast at v1 scale).

## Further Notes

- Unauthenticated GitHub API requests are capped at 60/hour (`GITHUB_TOKEN` is currently empty in `backend/.env`). Fine for Phase 3 manual tests; populate before Phase 4.
- `sources` + `source_messages` remain persisted on `/ingest` so raw message bodies stay immutable and server-owned for **Evidence Span** verification on `/commit`.
