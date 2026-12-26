# 01: Backend scaffold, env guard, and DB-backed health check

**What to build:** A runnable FastAPI service managed with `uv` that loads environment configuration (failing loudly when `DATABASE_URL` or `OPENROUTER_API_KEY` is missing), configures CORS for local frontend dev (`localhost:3000`), and exposes `GET /health` checking live Postgres connectivity (`SELECT 1`, returning HTTP `200` when healthy or `503` when unreachable).

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Project dependencies are declared and locked with `uv` (`fastapi`, `uvicorn`, `psycopg[binary]`, `httpx`, `pydantic`, `python-dotenv`, dev: `pytest`).
- [ ] Startup config loads `DATABASE_URL`, `OPENROUTER_API_KEY`, optional `GITHUB_TOKEN`, optional `EXTRACTION_MODEL` (no hardcoded default model slug), `EMBEDDING_MODEL`, `EMBEDDING_DIM`, and `CORS_ORIGINS`.
- [ ] Missing `DATABASE_URL` or `OPENROUTER_API_KEY` raises a clear startup error without printing secret values.
- [ ] `GET /health` runs `SELECT 1` and returns HTTP `200` when Postgres is reachable and HTTP `503` when Postgres is unreachable.
- [ ] Automated tests cover `GET /health` (`200` and `503`) and missing-env failures and pass via `uv run pytest`.
