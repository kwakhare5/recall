---
name: verify-recall
description: "Verify Recall's web UI (Next.js at localhost:3000) and API (FastAPI at localhost:8000) end-to-end the way a user does. Use when proving UI flows, API contracts, verbatim evidence highlighting, or conflict resolution before shipping changes."
---

# Verify Recall

Recall has two local surfaces:
- **Web UI** (`frontend/`): Next.js App Router on `http://localhost:3000` (`/` static landing preview using `mock-data.ts`, `/app` live workspace backed by the server-side proxy `/api/recall/[...path]`).
- **HTTP API** (`backend/`): FastAPI on `http://localhost:8000` (`/health`, `/cards`, `/cards/{id}`, `/cards/{id}/live`, `/cards/{id}/ingest`, `/cards/{id}/ingest/stream`, `/cards/{id}/commit`, `/conflicts/{id}/resolve`, `/facts/{id}/kill`, `/facts/{id}/edit`, `/facts/{id}/undo`, `/search`).
- **Optional safety/observability env vars:** `RECALL_API_KEY`, `AUTH_REQUIRED_FOR_READS`, `PROPOSAL_SIGNING_SECRET`, `TRUST_PROXY_HOPS`, `MODEL_PRICING_JSON`.

## Launch

Two terminals (or background daemons) from the repo root `d:\recall`:

1. **Database migrations** (once per empty DB; requires `backend/.env` with `DATABASE_URL`):
   ```powershell
   cd d:\recall\backend; uv run python -m app.db
   ```
2. **Backend API** (port `8000`):
   ```powershell
   cd d:\recall\backend; uv run uvicorn app.main:get_app --factory --host 127.0.0.1 --port 8000
   ```
   Ready when `GET http://127.0.0.1:8000/health` returns `200` with `{"status":"ok","db":"ok"}`.
   (Missing `DATABASE_URL`, `GEMINI_API_KEY`, or chat key (`GEMINI_CHAT_API_KEY` / `GROQ_API_KEY`) fails loudly at startup.)
3. **Frontend UI** (port `3000`):
   ```powershell
   cd d:\recall\frontend; npm run dev -- --port 3000
   ```
   Ready when `GET http://127.0.0.1:3000/` and `GET http://127.0.0.1:3000/app` return `200`.

### Isolation note
Backend and frontend share whatever `DATABASE_URL` is configured in `backend/.env` (typically Neon Postgres). Do **not** run two live mutation sessions against the same database concurrently, and do **not** run bulk paid Groq/Gemini evals without explicit approval. For isolated, zero-cost automated checks, use `backend/tests/` and `eval/tests/` (they use `httpx.MockTransport` / fakes).

## Doctor

Run the read-only health script before driving anything:

```powershell
powershell -ExecutionPolicy Bypass -File d:\recall\.agents\skills\verify-recall\scripts\doctor.ps1
```

Checks:
- `GET http://127.0.0.1:8000/health` (`200`, `status: ok`, `db: ok`)
- `GET http://127.0.0.1:3000/` (`200`)
- `GET http://127.0.0.1:3000/app` (`200`)
- Required env keys exist (names only; never prints secret values) in `backend/.env`

Optional `-FrontendUrl` and `-BackendUrl` parameters override defaults. Exit code `0` means both surfaces are reachable and worth driving; non-zero prints the exact failing check.

## Drive

- **Browser UI (`/` and `/app`):** use the built-in browser subagent (or Playwright/CDP) targeting real user handles (button text, link text, placeholders, URL query params `?card=<id>&fact=<id>&view=timeline`). Do not call React setters or mock backend routes in live UI proofs.
- **API checks:** use `Invoke-RestMethod` (PowerShell) against `http://127.0.0.1:8000` with JSON bodies matching the documented routes.
- **Offline automated checks (no live API cost):**
  ```powershell
  cd d:\recall\backend; uv run pytest -q
  cd d:\recall\backend; uv run pytest ..\eval\tests -q
  cd d:\recall\frontend; npm run lint
  cd d:\recall\frontend; npm run build
  cd d:\recall\frontend; npm run test:e2e
  ```
  *(Playwright E2E starts isolated servers on ports `3100`/`8010` backed by a rolled-back Neon Postgres transaction and mocked external Gemini/Groq HTTP calls. If using a preinstalled Chromium revision, set `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH`.)*

See [features/README.md](./features/README.md) for the full feature map and step-by-step recipes.

## Evidence

Save proof artifacts under `d:\recall\.scratch\verify\<run-id>\` (never delete this directory during cleanup):
- **UI proof:** screenshot + brief note of the URL, action taken, and visible end state (e.g. exact quote highlighted, status pill text, lowercase casing check).
- **API proof:** exact PowerShell command, HTTP status, and response JSON output.
- **Mutation proof:** after creating a card, committing proposals, or resolving a conflict, reload the page (or call `GET /cards/{id}`) to prove persistence.
- **Proof standards:** exercise the real user path; capture both action and resulting state; never treat a skipped check or mock landing preview as proof of the live API path.

## Cleanup

- Stop only the processes **you** started (by saved PID or background task ID — never `Stop-Process -Name node` or `python`).
- For test cards created on a live DB during verification, note their IDs clearly (recall does not have a delete-card UI/API yet, so avoid polluting production DBs; prefer isolated test DB or automated pytest for destructive/repeated tests).
- Never delete `d:\recall\.scratch\verify\<run-id>\` — proof artifacts survive teardown.

## Helpers

- `scripts/doctor.ps1` — read-only health check for backend `/health`, frontend `/` and `/app`, and required env key presence (names only).
  ```powershell
  powershell -ExecutionPolicy Bypass -File d:\recall\.agents\skills\verify-recall\scripts\doctor.ps1
  ```
