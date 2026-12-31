# ARCHITECTURE.md — Technical Blueprint

The single source of truth for **how** Recall is built. Updated whenever modules, schema, or backend decisions change.

---

## System overview
```text
[Next.js Frontend :3000]  ( / landing, /app workspace, /api/recall/[...path] proxy )
          │
          │ HTTP JSON / SSE (attaches X-API-Key + X-Recall-Client-IP)
          ▼
[FastAPI Backend :8000]
   ├── config.py             (env loader, fails loud on missing keys)
   ├── security.py           (optional RECALL_API_KEY, sliding-window rate limit, HMAC proposalToken)
   ├── observability.py      (JSON request logs, X-Request-ID, Server-Timing, ingest_runs ledger)
   ├── db.py + migrations/   (Neon Postgres + pgvector via psycopg v3, 0001–0004)
   ├── ingest/               (raw text + idempotent GitHub REST fetcher + SSE stream)
   ├── extract/              (chunked chat extraction + verbatim Evidence Span verifier)
   ├── judge/                (batched embeddings + pgvector + Kill/Confirm/Conflict/Unrelated)
   └── api/                  (REST + SSE endpoints matching frontend/src/lib/types.ts)

[eval/ harness]   ──► reuses ingest/ + extract/ + judge/ on frozen v1 (46) + draft v2 (24 + 7 Cards)
```

## Modules and responsibilities
| Module / Service | Location | Owns | Boundary / Interface |
|---|---|---|---|
| Frontend app | `frontend/` | Landing page (`/`), interactive **Card**, **Lineage**, **Add thread** (SSE progress), **Source proof**, and **Timeline** views (`/app`), TanStack Query + URL state sync, Playwright E2E, and server-side `/api/recall/[...path]` proxy | HTTP JSON / SSE to backend (`frontend/src/lib/api.ts`, `ingest-stream.ts`) |
| Config & startup guard | `backend/app/config.py` | Loads env vars; fails loud if `DATABASE_URL`, chat key (`GEMINI_CHAT_API_KEY` or `GROQ_API_KEY`), `GEMINI_API_KEY`, or `EXTRACTION_MODEL` is missing | Imported by app & scripts |
| Security & rate limiting | `backend/app/security.py` | Shared `RECALL_API_KEY` check (`AUTH_REQUIRED_FOR_READS`), bounded sliding-window rate limiter (`TRUST_PROXY_HOPS`, `X-Recall-Client-IP`), and HMAC `proposalToken` signing/verification | Middleware & `/ingest`/`/commit` |
| Observability & cost ledger | `backend/app/observability.py` | `X-Request-ID`, `Server-Timing` spans, JSON request logs, `MODEL_PRICING_JSON` parsing, and `ingest_runs` ledger writes | Middleware & ingest commit |
| Database & migrations | `backend/app/db.py`, `backend/migrations/` | `psycopg` v3 connection helper and idempotent numbered SQL migrations `0001`–`0004` (`schema_migrations` table) | SQL queries (parameterized only) |
| Ingest & GitHub fetcher | `backend/app/ingest/` | Raw text saving; GitHub issue/PR REST fetcher (`/pulls/{n}`, `ETag`/`304`, `since`, `:edit:<hash8>` snapshots, parallel PR comments/reviews/review-comments) skipping already-seen `external_message_id`s | Called by `/ingest`, `/ingest/stream`, and `eval/` |
| Extractor & proof checker | `backend/app/extract/` | Token/char-budgeted chat extraction (default `EXTRACTION_BATCH_SIZE=2`, parallel when unpaced, server-filled `author`/`date`, preserving `[bot]` fix/review messages) and pure-Python exact substring verifier | Called by `/ingest` and `eval/` |
| Judgment engine | `backend/app/judge/` | Batched Gemini embeddings (`:batchEmbedContents`, `:.7f`), single-query `UNNEST` + `CROSS JOIN LATERAL` `pgvector` lookup with HNSW `iterative_scan`/`ef_search` guard (cutoff `0.65`, derived `message_kind` + `evidence_quote`), batched multi-fact judging of independent components (with single-item fallback), and shared `cosine_similarity` | Called by `/ingest` and `eval/` |
| Ingest workflow modules | `backend/app/ingest/` | Split into `github.py` (retries, per-request auth, empty-post skip, review diff context), `service.py` (bulk `UNNEST` message inserts, advisory lock), `embedding_cache.py` (global `(claim, model, dim)` cache), `overlay.py` (same-batch overlay, component partitioning, orphan promotion), `commit.py` (bulk UUID insert, `409` stale checks, dedup lock), and `workflow.py` (orchestration) | Called by `/ingest`, `/commit`, and `eval/` |
| HTTP API routes | `backend/app/api/` | Cards (2-query detail with `LATERAL` `canUndo`, inline proof offsets & derived GitHub deep-links, gzip + `ETag`/`304`), search (`GET /search` FTS + opt-in `?semantic=true`), ingest + SSE stream, commit (`409` stale-target + optional `proposalToken`), conflict resolve (`FOR UPDATE` + `409`), manual `/facts/{id}/{kill,edit,undo}`, and read-only `/live` endpoint | REST + SSE HTTP (`:8000`) |
| Eval harness | `eval/` | Labeled public GitHub datasets (v1: `46` verified threads; v2: `24` draft threads, `531` verbatim-verified facts + `7` multi-thread **Card** cases with `11` `cross_thread_links`) + parity replay + pure-Python Hungarian matcher & conflict-group scorer | Local CLI scripts |

## Data and storage (`Neon Postgres + pgvector`)
- **Primary store:** Neon Postgres with `pgvector` (ADR 0002), accessed with `psycopg` v3 (`prepare_threshold=None` for Neon's `-pooler` URL) and numbered SQL files (`backend/migrations/*.sql`).
- **Tables (`uuid` PKs via `gen_random_uuid()` unless noted; migrations `0001`–`0004`):**
  - `cards` — `id`, `name`, `subtitle`, `created_at`
  - `sources` — `id`, `card_id`, `kind`, `title`, `author`, `date`, `url`, `body`, `external_etag`, `pr_merged`, `pr_draft`, `merged_by`, `closed_at`, `created_at` (partial unique `(card_id, url)` where `url IS NOT NULL`)
  - `source_messages` — `id`, `source_id`, `external_message_id`, `author`, `posted_at`, `body`, `html_url`, `author_association`, `review_state`, `diff_context`, `content_hash`, `created_at` (unique `(source_id, external_message_id)`; pasted raw text uses `'raw'`; edited GitHub comments append `:edit:<hash8>`)
  - `facts` — `id`, `card_id`, `source_id`, `source_message_id NOT NULL`, `claim`, `lane`, `author`, `date`, `status` (`live`/`dead`/`conflict`), `evidence_quote`, `evidence_start`, `evidence_end`, `evidence_verified`, `replaces_fact_id`, `killed_by_fact_id`, `killed_at`, `resolved_by`, `conflict_group_id`, `embedding vector(1536)`, `tsv tsvector`, `embedding_model`, `embedding_dim`, `confirms_fact_id`, `confirmed_count`, `last_confirmed_at`, `confidence`, `created_at` (`CHECK` enforces offsets both `NULL` when `evidence_verified = false`, both non-`NULL` when `true`)
  - `embedding_cache` (`0003`) — composite PK `(text_hash, model, dim)`, `embedding vector`, `updated_at`
  - `facts_audit` (`0003`) — append-only audit trail (`id`, `fact_id`, `card_id`, `event_type`, `actor`, `detail jsonb`, `created_at`) backing `canUndo` and undo/kill/edit history
  - `ingest_runs` (`0004`) — token/cost/timing ledger (`id`, `card_id`, `source_id`, `models text[]`, `prompt_tokens`, `completion_tokens`, `estimated_usd numeric(12,6)`, `duration_ms`, `facts_extracted`, `facts_verified`, `created_at`)
- **Key invariants:**
  - **Cards** group multiple **Sources** and **Facts** (ADR 0004).
  - **Facts** are atomic and never deleted or merged (ADR 0001).
  - **Dead** facts keep `killed_by_fact_id`, `killed_at`, and `resolved_by` (`ai` or `human`).
  - **Evidence Spans** are verified verbatim strictly against that exact `source_message.body` (not a concatenated thread); misses are stored with `evidence_verified = false` and `NULL` offsets (ADR 0005).
  - GitHub re-imports are idempotent using `source_url` + `external_message_id` (ADR 0004).
  - `Card.summary` and `Card.lastQuote` are computed dynamically in SQL from the newest **Fact** / **Source** (no extra LLM call, never stale).

## API endpoints
- `GET /health` — server + DB check (`SELECT 1`, returns `200` / `503`; always public and exempt from rate limits)
- `GET /search` — cross-card full-text search (`?q=`, optional `?semantic=true` hybrid RRF)
- `GET /cards`, `POST /cards`, `GET /cards/{id}` — card list, create, and full card view (`sources` + `facts` with `canUndo` via `LEFT JOIN LATERAL` against `facts_audit`)
- `GET /cards/{id}`, `GET /cards/{id}/live` — return `ETag` + `Cache-Control: no-cache` (`304 Not Modified` on matching `If-None-Match`); `GET /cards/{id}` includes inline `evidenceStart`, `evidenceEnd`, `messageBody`, `messageAuthor`, `messageDate`, and derived GitHub `messageUrl`
- `POST /cards/{id}/ingest`, `POST /cards/{id}/ingest/stream` — saves **Source** + new `source_messages`, extracts atomic **Facts**, verifies **Evidence Spans**, and returns **stateless** proposals (SSE stream emits progress + `event: timing`; rejects both `githubUrl` + `rawText` or `rawText > 200_000` chars with `400`; maps upstream errors to `429`/`502`/`503`)
- `POST /cards/{id}/commit` — bulk-inserts accepted proposals (`accept`, `fix`, or `keep both`) with client-assigned UUIDs, optional HMAC `proposalToken` verification, `(card_id, source_id)` advisory lock dedup, and `409 Conflict` on stale targets
- `POST /conflicts/{group_id}/resolve` — locks rows (`FOR UPDATE`), returns `409 Conflict` if already resolved, marks winner **Live** and loser **Dead** (`killed_by_fact_id = winner`, `resolved_by = human`, ADR 0005)
- `POST /facts/{fact_id}/kill`, `POST /facts/{fact_id}/edit`, `POST /facts/{fact_id}/undo` — append-only manual retraction, claim/lane edit, and undo backed by `facts_audit`
- `GET /cards/{id}/live` — read-only `"what is true now?"` endpoint for AI agents (returns `live` facts, active `conflicts`, proof fields `evidenceQuote`/`sourceId`/`sourceUrl`, optional `?lane=` and `?include_dead=true`)
- `backend/app/mcp_server.py` — thin read-only stdio **MCP** server wrapping `RECALL_API_URL` with a shared keep-alive HTTP client (`list_cards`, `get_live_facts`, `get_card`; no DB creds)

## External dependencies and env vars
- **Services:**
  - Neon Postgres (`pgvector`) — relational state and vector similarity search
  - Groq — chat models (free tier `openai/gpt-oss-120b` / `qwen/qwen3.8-27b`, OpenAI-compatible REST endpoint)
  - Google Gemini API — embeddings (`gemini-embedding-001`, `1536` dims via `outputDimensionality`, configurable) (supersedes ADR 0003)
  - GitHub REST API — fetches public issue/PR threads and comments (ADR 0004)
- **Env var names only (never values):** `DATABASE_URL`, `GEMINI_API_KEY` (embeddings), `GEMINI_CHAT_API_KEY` or `GROQ_API_KEY` (chat), `CHAT_API_URL` (optional), `GITHUB_TOKEN` (optional), `EXTRACTION_MODEL` (required), `JUDGMENT_MODEL` (optional, defaults to `EXTRACTION_MODEL`), `EXTRACTION_BATCH_SIZE` (optional, default `2`), `EXTRACT_MAX_CHUNK_CHARS` (optional, default `8000`), `EXTRACT_CONTEXT_WINDOW` (optional, default `0`), `ENABLE_QUOTE_REPAIR` (optional, default `false`), `ENABLE_HYBRID_RRF` (optional, default `false`), `RRF_LANE_BOOST` (optional, default `0.0`), `FRONTIER_MODEL` / `FRONTIER_API_KEY` / `FRONTIER_API_URL` (optional), `CHAT_MAX_TOKENS` (optional), `CHAT_REASONING_EFFORT` (optional), `EMBEDDING_MODEL`, `EMBEDDING_DIM`, `CORS_ORIGINS`, `RECALL_API_KEY` (optional, set in prod on Vercel + Render), `AUTH_REQUIRED_FOR_READS` (optional, `true` in prod on Render), `PROPOSAL_SIGNING_SECRET` (optional, set in prod on Render), `PROPOSAL_TOKEN_TTL_SECONDS` (optional, default `3600`), `RATE_LIMIT_INGEST_PER_MIN` / `RATE_LIMIT_WRITE_PER_MIN` / `RATE_LIMIT_READ_PER_MIN` (optional), `TRUST_PROXY_HOPS` (optional, `1` in prod on Render), `MODEL_PRICING_JSON` (optional, set in prod on Render), `RECALL_API_URL` (optional server-side proxy target), `NEXT_PUBLIC_API_URL`

## Key flows
### Ingest → Extract → Judge → Save
1. User pastes raw text or submits a GitHub issue/PR URL for a **Card** (`POST /cards/{id}/ingest`).
2. `ingest/` checks already-imported GitHub message IDs and fetches PR comments, reviews, and review comments in parallel.
3. `extract/` chunks new messages chronologically (`EXTRACTION_BATCH_SIZE`, default `2`, preserving `[bot]` fix/review messages) to pull atomic candidate **Facts** with **Lane**, author, date, and verbatim quote.
4. `extract/verify.py` checks each quote against its exact `source_message.body` (sets offsets or flags `unverified`).
5. `judge/` embeds all extracted claims via `:batchEmbedContents`, loads `pgvector` neighbors in one closed DB read (cutoff `0.65`, derived `message_kind` + `evidence_quote`), and judges independent components in parallel (paced serial when `min_chat_interval_s > 0`).
6. `ingest/` persists **Source** + new `source_messages` after proposal building; the user reviews stateless proposals (`accept`, `fix`, or `keep both`), and `POST /cards/{id}/commit` batch-loads references and writes reviewed **Facts** to Postgres.

### Human conflict resolution
1. User picks the winning **Fact** in a **Conflict** group (`Card` or `Lineage` view).
2. `POST /conflicts/{group_id}/resolve` marks the winner **Live** and the loser **Dead** (`killed_by_fact_id = winner`, `resolved_by = human`).

## Decisions
- Permanent architectural trade-offs live in `docs/adr/0001`–`0006`.
- Temporary build specs and ordered tickets live in `.scratch/<feature>/` only while building.
