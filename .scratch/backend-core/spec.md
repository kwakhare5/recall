# Phase 2 Spec — Backend Core (`backend/`)

**Status:** ready-for-agent

## Problem Statement

Recall currently has only a frontend workspace using mock data. To track real project decisions—what is **Live**, **Dead**, or **Conflict** with verbatim proof—the team needs a backend core that connects to Postgres with `pgvector`, pulls messy GitHub issue/PR threads and pasted raw text without duplicating already-seen messages, extracts atomic **Facts** through a single configurable model provider, and verifies every **Evidence Span** against the exact source message before anything is trusted or stored.

## Solution

Build the FastAPI backend core in `backend/` with four vertical capabilities:
1. A verified runtime scaffold with strict startup environment checks and a database-backed health endpoint.
2. A Neon Postgres + `pgvector` schema and idempotent numbered SQL migration runner enforcing Recall's domain invariants in the database itself.
3. An idempotent ingest layer supporting both pasted raw text and full GitHub issue/PR threads (all 4 PR endpoints with pagination and per-**Card** deduplication).
4. An OpenRouter-backed **Fact** extractor (with no hardcoded extraction model name until the user provides the key and model choice) paired with a verbatim **Evidence Span** offset verifier.

## User Stories

1. As a developer starting the backend, I want startup to fail loudly if `DATABASE_URL` or `OPENROUTER_API_KEY` is missing, so that misconfigured environments never fail silently later.
2. As a developer or deployment check, I want `GET /health` to verify live Postgres connectivity (`SELECT 1`) and return `200` when healthy or `503` when unreachable, so that I know the service is truly ready.
3. As a developer, I want schema migrations to be plain numbered SQL files tracked in a `schema_migrations` table, so that applying migrations repeatedly is safe and requires no heavy ORM.
4. As a developer using Neon's pooled connection URL, I want Postgres connections to work cleanly in transaction pooling mode (`prepare_threshold=None`), so that a single `DATABASE_URL` works without prepared-statement errors.
5. As a user grouping project discussions, I want every **Card** to hold its own **Sources** and **Facts** with `uuid` identifiers, so that importing the same GitHub URL into two different **Cards** keeps them independent.
6. As a user auditing a decision, I want every **Source** and individual message (`source_messages`) preserved verbatim with its author and timestamp, so that **Facts** always trace back to the exact original message.
7. As a user pasting raw notes (call note, Slack dump, email), I want the pasted text saved as a single immutable `raw` message under a **Source**, so that character offsets stay exact.
8. As a user importing a GitHub issue URL, I want the backend to fetch the main issue body and all paginated conversation comments, so that no reply in a long thread is missed.
9. As a user importing a GitHub PR URL, I want the backend to fetch all 4 PR text locations—main post, conversation comments, non-empty review summaries, and inline code review comments—so that decisions buried in code review are captured.
10. As a user re-importing the same GitHub URL into the same **Card**, I want already-imported messages skipped by their prefixed `external_message_id`, so that only new messages are returned for extraction.
11. As a developer without a `GITHUB_TOKEN`, I want public GitHub imports to still work within GitHub's anonymous rate limit, and to use `GITHUB_TOKEN` automatically when set.
12. As a user extracting decisions from new messages, I want the OpenRouter extraction client to request strict JSON atomic **Facts** (one claim per **Fact**, short lowercase **Lane**, author, date, verbatim `evidence_quote`, and `source_message_id`), so that downstream **Judgments** stay auditable.
13. As a user who has not yet chosen an extraction model, I want `EXTRACTION_MODEL` read from environment configuration with no hardcoded default model name, so that live extraction fails loudly if unset while unit tests run cleanly with boundary fakes.
14. As a user reading **Source** proof, I want every extracted `evidence_quote` checked strictly against the exact `source_message.body` it came from, storing exact character offsets when matched and flagging `evidence_verified = false` with `NULL` offsets on any mismatch.
15. As a developer enforcing data integrity, I want the database schema itself to forbid a **Fact** without a `source_message_id` and to forbid half-populated evidence offsets, so that invalid proof cannot be stored.

## Implementation Decisions

- **DB layer & migrations:** `psycopg` v3 with `prepare_threshold=None` (supports Neon `-pooler` transaction mode with a single `DATABASE_URL`). Plain numbered SQL migration files tracked in `schema_migrations` (no SQLAlchemy/Alembic).
- **Schema & invariants:**
  - `CREATE EXTENSION IF NOT EXISTS vector;`
  - `uuid` primary keys (`gen_random_uuid()`, serialized as strings to match the frontend type contract).
  - `cards`: `id`, `name`, `subtitle`, `created_at`.
  - `sources`: `id`, `card_id`, `kind`, `title`, `author`, `date`, `url`, `body`, `created_at`, partial unique `(card_id, url)` where `url IS NOT NULL`.
  - `source_messages`: `id`, `source_id`, `external_message_id`, `author`, `posted_at`, `body`, `created_at`, unique `(source_id, external_message_id)`.
  - `facts`: `id`, `card_id`, `source_id`, `source_message_id NOT NULL`, `claim`, `lane`, `author`, `date`, `status` (`live` / `dead` / `conflict`), `evidence_quote`, `evidence_start`, `evidence_end`, `evidence_verified`, `replaces_fact_id`, `killed_by_fact_id`, `killed_at`, `resolved_by`, `conflict_group_id`, `embedding vector(1536)`, `created_at`.
  - `CHECK` constraint on `facts`: when `evidence_verified = false`, both `evidence_start` and `evidence_end` must be `NULL`; when `true`, both must be non-`NULL`.
  - Parameterized SQL queries only.
- **Health endpoint:** `GET /health` executes `SELECT 1` against Postgres and returns HTTP `200` when reachable or `503` when unreachable.
- **GitHub REST fetcher:**
  - Parses `github.com/{owner}/{repo}/issues/{number}` and `github.com/{owner}/{repo}/pull/{number}`.
  - Issues fetch main post + conversation comments. PRs fetch all 4 endpoints: main post, conversation comments, review summaries (skipping empty bodies), and inline code review comments.
  - Paginates with `per_page=100` following `Link: rel="next"`.
  - Prefixes `external_message_id` by origin (`issue:{id}`, `comment:{id}`, `review:{id}`, `review_comment:{id}`) so IDs never collide across endpoints.
  - Raw pasted text is stored as a single `source_message` with `external_message_id = 'raw'`.
  - Re-importing a GitHub URL into the same **Card** reuses the existing **Source** row and appends only unseen `source_messages`, returning only the newly added messages for extraction.
- **Extraction & verbatim proof verifier:**
  - OpenRouter single provider (ADR 0003). `EXTRACTION_MODEL` is env-only with no hardcoded default slug; calling live extraction without it raises a clear configuration error.
  - Embedding model config stays `openai/text-embedding-3-small` (`1536` dims) via `EMBEDDING_MODEL` / `EMBEDDING_DIM`.
  - Verifier is pure exact substring matching strictly against the target `source_message.body` (never a concatenated thread). Misses return `(None, None, False)` (never guessed highlights, ADR 0005).
- **Proposal state & dynamic Card summaries (enforced across Phase 2/3):** Proposals remain stateless until commit (no `pending` rows in `facts`). `Card.summary` and `Card.lastQuote` are computed dynamically in SQL in Phase 3 (zero extra LLM calls).
- **ADRs enforced:** ADR 0001 (atomic **Facts**, no merge), ADR 0002 (Neon Postgres + `pgvector`), ADR 0003 (OpenRouter single provider), ADR 0004 (**Card** per project + GitHub REST), ADR 0005 (verbatim offsets + non-destructive conflict resolution).

## Testing Decisions

- Test external behavior through public interfaces and HTTP boundaries; do not mock project code or databases. Boundary fakes for external HTTP APIs (GitHub REST, OpenRouter) are allowed.
- **Seams tested:**
  - Config & health seam: missing required env vars fail loud; `GET /health` returns `200` with healthy DB and `503` when DB fails.
  - Schema & migration seam: applying migrations twice against Postgres is idempotent; `vector` extension, unique constraints, `source_message_id NOT NULL`, and evidence offset `CHECK` constraint are verified directly.
  - Ingest seam: URL parsing, all 4 PR endpoints + pagination + empty review skip, raw text persistence, and re-import deduplication returning only new messages (GitHub HTTP boundary fake).
  - Extraction & proof seam: exact substring offset matching, `unverified` fallback on altered/hallucinated quotes, missing `EXTRACTION_MODEL` error, and OpenRouter JSON response parsing (OpenRouter HTTP boundary fake).

## Out of Scope

- **Judgment** engine (`kill` / `confirm` / `conflict` / `unrelated`), embeddings generation, and wiring `/app` to the backend API (Phase 3).
- Full REST endpoints for cards/commit/conflict resolution beyond `GET /health` (Phase 3).
- 100-thread public GitHub benchmark harness and labeled dataset (Phase 4).
- Read-only agent endpoint `GET /cards/{id}/live` / MCP tool (Phase 5).
- Hardcoding any extraction model slug before the user provides `OPENROUTER_API_KEY` and chooses one.

## Further Notes

- `uv 0.11.26` is installed locally; `backend/.env` (gitignored) currently has a pooled `DATABASE_URL`. `OPENROUTER_API_KEY` and `GITHUB_TOKEN` are not yet set.
- If Neon's `-pooler` endpoint rejects `CREATE EXTENSION IF NOT EXISTS vector` during ticket `02`, switch migrations to the direct Neon URL.
