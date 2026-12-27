# Phase 5 — Agent API, Read-Only MCP, and Review Label Cleanup

**Status:** ready-for-agent  
**ADR context:** `docs/adr/0001`–`0006` (specifically `0006-byok-and-per-card-embeddings.md` for deferred BYOK).

## Problem Statement

AI coding agents and engineering teammates need a fast, read-only way to ask *"what is true right now?"* for a **Card** without scraping the web UI, pulling **Dead** noise, or touching Postgres directly. At the same time, the eval and landing copy still distinguish between human-reviewed and AI-reviewed labels instead of simply using `review`.

## Solution

1. Add a read-only `GET /cards/{id}/live` endpoint returning **Live** **Facts**, active **Conflicts** (flagged so agents never act blindly on a contested claim), source proof (`evidenceQuote`, `sourceId`, `url`), and `lastUpdated`, with optional `?lane=` filtering and `?include_dead=true` opt-in.
2. Add a thin, read-only **MCP** server (stdio) exposing `list_cards`, `get_live_facts`, and `get_card` over the existing HTTP API (`RECALL_API_URL`) with zero database credentials on the agent's machine.
3. Remove `human`/`ai` review split labels from eval output/notes and `/` landing copy so those surfaces simply use `review` (no source labels on numbers), while keeping `resolved_by` in Postgres for **Conflict** resolution history.

## User Stories

1. As an AI coding agent, I want to query `GET /cards/{id}/live` for a **Card**, so that I get only **Live** **Facts** and active **Conflicts** without parsing **Dead** history.
2. As an AI coding agent, I want each returned **Fact** to include `evidenceQuote`, `sourceId`, and the **Source** `url` (when present), so that I can cite or double-check the exact message before acting.
3. As an AI coding agent, I want active **Conflicts** returned alongside **Live** **Facts**, so that I do not treat a contested decision as settled.
4. As an AI coding agent, I want to filter `GET /cards/{id}/live` with `?lane=<name>`, so that I only read decisions relevant to my current task.
5. As an AI coding agent, I want an optional `?include_dead=true` flag, so that I can inspect replaced **Facts** when debugging why a decision changed.
6. As a developer using Cursor, Claude Code, or Antigravity, I want a local stdio **MCP** server with `list_cards`, `get_live_facts`, and `get_card`, so that my agent can query Recall memory directly.
7. As a team member running the **MCP** server, I want it to talk only to `RECALL_API_URL` over HTTP, so that I never need to share `DATABASE_URL` or LLM keys with agent machines.
8. As a reader viewing the eval report or landing page (`/`), I want to see `review` without `human`/`ai` split labels on the numbers, so that the presentation stays simple and uncluttered.
9. As a maintainer, I want `resolved_by` preserved in the `facts` table when a **Conflict** is resolved, so that **Conflict** history remains auditable (`ADR 0005`).
10. As a user, I want Recall's default models (Groq + Gemini) kept unchanged in Phase 5, so that the system continues working out of the box.

## Implementation Decisions

- **API contract (`GET /cards/{id}/live`):**
  - Read-only endpoint on the existing FastAPI cards router.
  - Returns `404` for invalid or missing **Card** IDs (same convention as `GET /cards/{id}`).
  - Response shape:
    - `cardId`, `name`, `lastUpdated`
    - `live`: array of **Live** **Facts** (`id`, `claim`, `lane`, `author`, `date`, `dateLabel`, `sourceId`, `sourceUrl`, `evidenceQuote`, `evidenceVerified`, optional `replacesFactId`)
    - `conflicts`: array of **Conflict** groups (each group has `conflictGroupId` and `facts` array with the same proof fields so callers clearly see both sides)
    - `dead`: omitted unless `?include_dead=true`, in which case it lists **Dead** **Facts** with `killedByFactId` and `killedDateLabel`
  - Query params:
    - `lane` (optional, trimmed lowercase exact match)
    - `include_dead` (optional boolean, default `false`)
  - No schema migration required; uses existing `cards`, `sources`, and `facts` tables.
- **MCP server (new dependency: `mcp`):**
  - Standalone thin stdio **MCP** server module calling `RECALL_API_URL` (default `http://localhost:8000`) via `httpx`.
  - Read-only tools only:
    - `list_cards()` → `GET /cards`
    - `get_live_facts(card_id, lane=None, include_dead=False)` → `GET /cards/{card_id}/live`
    - `get_card(card_id)` → `GET /cards/{card_id}`
  - Fails clearly with an actionable message if `RECALL_API_URL` is unreachable or returns non-2xx.
  - Does not import DB code, require `DATABASE_URL`, or expose write tools.
- **Review label cleanup:**
  - Replace `human`/`ai` review wording in eval notes/validation messages and `/` landing copy with plain `review` wording (no source labels on numbers).
  - Keep `facts.resolved_by` untouched in Postgres and API conflict resolution (`ADR 0005`).
  - Keep `/` honest that the 100-thread eval is a plan until verified Phase 4 results are produced (no fake/placeholder numbers).
- **Docs update:**
  - Update `TASKS.md` and `ARCHITECTURE.md` only where Phase 5 changes what exists (`GET /cards/{id}/live` + MCP server).

## Testing Decisions

- Test through public interfaces only (FastAPI HTTP endpoints via `TestClient` / real Neon test data pattern already used in `backend/tests/`, and MCP tool functions backed by a real HTTP mock transport at the network boundary).
- Do not mock project modules or Postgres.
- **What to verify:**
  - `GET /cards/{id}/live`: returns `live` facts + `conflicts` + source `url` + `evidenceQuote`, omits `dead` by default, includes `dead` with `?include_dead=true`, filters accurately with `?lane=`, returns `404` on unknown/malformed UUID.
  - **MCP** tools: `list_cards`, `get_live_facts` (with/without `lane` and `include_dead`), `get_card` return exact API payloads and surface clear errors on HTTP `404` / connection failures.
  - Eval harness tests and frontend `npm run lint` + `npm run build` pass cleanly after label cleanup.

## Out of Scope

- **BYOK** implementation (per-**Card** `embedding_model` schema change, re-embed job, per-request header overrides) — deferred to its own follow-up spec per `ADR 0006`.
- Write **MCP** tools (`ingest`, `commit`, `resolve_conflict`).
- Remote/hosted Streamable HTTP **MCP** deployment and auth.
- Running or publishing final 100-thread Phase 4 benchmark numbers.
- Removing `resolved_by` from Postgres or **Conflict** resolution.

## Further Notes

- Adding the `mcp` Python package is a new dependency; approving this spec ("go") approves adding it to the backend environment.
- Default models (Groq for chat, Gemini for embeddings) remain unchanged.
