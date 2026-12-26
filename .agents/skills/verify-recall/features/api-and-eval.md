# API and eval harness

Direct verification of the FastAPI backend endpoints and the zero-cost offline `pytest` / eval suites without needing a browser or live LLM spend.

## Sub-features

- `api-health` checks `GET /health` returns `200` with `{"status":"ok","db":"ok"}` (or `503` when DB is unreachable).
- `api-cards-crud` checks `GET /cards`, `POST /cards`, `GET /cards/{id}`, and `404` on invalid/missing UUIDs.
- `api-offline-tests` exercises ingest, extraction verification, embeddings, judgment, conflict resolution, and DB schema via `backend/tests/`.
- `eval-offline-tests` exercises thread freezing, answer-key validation, in-memory replay, and scoring via `eval/tests/`.

## How to get to it (user POV)

- Call HTTP endpoints on `http://127.0.0.1:8000` with `Invoke-RestMethod` or `curl`.
- Run `pytest` from `d:\recall\backend`.

## Driving it with PowerShell

Preconditions:

- `uv` installed and `backend/.venv` synced (`cd d:\recall\backend; uv sync`).
- For live HTTP calls only: backend running on `127.0.0.1:8000`.

- **Health check.** Run `Invoke-RestMethod http://127.0.0.1:8000/health | ConvertTo-Json`. Expect `{"status": "ok", "db": "ok"}`.
- **List cards.** Run `Invoke-RestMethod http://127.0.0.1:8000/cards | ConvertTo-Json -Depth 4`. Expect a JSON array of cards.
- **Missing card 404.** Run `try { Invoke-WebRequest http://127.0.0.1:8000/cards/not-a-uuid -UseBasicParsing } catch { $_.Exception.Response.StatusCode.value__ }`. Expect `404`.
- **Backend pytest (offline/safe).** Run `cd d:\recall\backend; uv run pytest -q`. Expect exit code `0` (`31 passed`).
- **Eval pytest (offline/safe).** Run `cd d:\recall\backend; uv run pytest ..\eval\tests -q`. Expect exit code `0` (`4 passed`).
- **Frontend static checks.** Run `cd d:\recall\frontend; npm run lint; npm run build`. Expect exit code `0` with no errors.
- **Proof.** Save stdout and exit codes to `d:\recall\.scratch\verify\<run-id>\checks.txt`.

## Gotchas

- Never run paid bulk eval runs (e.g. full 100-thread Groq/Gemini benchmark) without explicit user approval.
- Remember to use PowerShell syntax (`;`, not `&&`) on Windows 5.1.
