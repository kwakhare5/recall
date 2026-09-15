# ARCHITECTURE.md — Technical Blueprint

Load on demand for structural changes or onboarding — not every session. Keep facts real and stack-specific to this project.

---

## System overview
```
[Next.js Frontend :3000]  ( / landing, /app workspace )
          │
          │ HTTP JSON
          ▼
[FastAPI Backend :8000]
   ├── GitHub REST API (optional GITHUB_TOKEN)
   ├── OpenRouter API  (DeepSeek Flash / frontier eval / embeddings)
   └── Neon Postgres + pgvector  (Cards, Sources, Facts, vectors)

[eval/ harness] ──► same fetcher + Judgment pipeline on 100 labeled GitHub threads
```

## Modules and responsibilities
| Module / Service | Location | Owns | Boundary / Interface |
|---|---|---|---|
| Frontend app | `frontend/` | Landing page (`/`), interactive **Card**, **Lineage**, **Add thread**, **Source proof**, and **Timeline** views (`/app`) | HTTP JSON to backend (currently mock data) |
| Backend API *(Phase 2)* | `backend/` | Ingest, verbatim **Evidence Span** verification, **Judgment** pipeline, conflict resolution, read-only agent query API | REST HTTP (`:8000`) |
| Eval harness *(Phase 4)* | `eval/` | Public GitHub thread dataset, ground-truth labels, cheap vs. frontier vs. Recall scorer | Local CLI scripts |

## Data and storage
- **Primary store:** Neon Postgres with `pgvector` (ADR 0002)
- **Schema / source of truth:** `backend/` SQL schema / migrations *(created in Phase 2)*
- **Key invariants:**
  - **Cards** group multiple **Sources** and **Facts** (ADR 0004).
  - **Facts** are atomic and never deleted or merged (ADR 0001).
  - **Dead** facts keep `killed_by_fact_id`, killed date, and `resolved_by` (`ai` or `human`).
  - **Evidence Spans** store verified verbatim character offsets against the immutable **Source** body (ADR 0005).
  - GitHub re-imports are idempotent using `source_url` + message IDs (ADR 0004).

## External dependencies and env vars
- **Services:**
  - Neon Postgres (`pgvector`) — relational state and vector similarity search
  - OpenRouter — chat models (DeepSeek Flash default + frontier benchmark) and embeddings (ADR 0003)
  - GitHub REST API — fetches public issue/PR threads and comments (ADR 0004)
- **Env var names only (never values):** `DATABASE_URL`, `OPENROUTER_API_KEY`, `GITHUB_TOKEN`, `NEXT_PUBLIC_API_URL`

## Key flows
### Ingest → Extract → Judge
1. User pastes raw text or submits a GitHub issue/PR URL for a **Card**.
2. Backend stores immutable **Source** content (skipping already-imported GitHub message IDs).
3. Extraction model pulls atomic candidate **Facts** with **Lane** label, author, timestamp, and verbatim quote.
4. Backend verifies each quote by exact substring offset (flags `unverified` if missing).
5. *(Phase 3)* Embed each **Fact**, query `pgvector` for related existing **Facts** in the same **Card**, and run **Judgment** (`kill` / `confirm` / `conflict` / `unrelated`).
6. User reviews proposals (`accept`, `fix`, or `keep both`) before saving to the **Card**.

### Human conflict resolution
1. User picks the winning **Fact** in a **Conflict** group (`Card` or `Lineage` view).
2. Backend marks the winner **Live** and the loser **Dead** (`killed_by_fact_id = winner`, `resolved_by = human`).

## Decisions
- Architectural decisions live in `docs/adr/0001`–`0005`.
