# Handoff — Recall

## Current state
- Repo: `d:\recall` (`origin` → `https://github.com/kwakhare5/recall.git`, branch `main`, pushed at `2b9a730`).
- **Phase 1 complete:** Next.js frontend in `frontend/` (`/` landing page with live interactive **Card** + **Source proof** previews; `/app` workspace with search, **Card**, **Lineage**, **Add thread**, **Source proof**, **Timeline** — currently mock data). `npm run lint` and `npm run build` both pass.
- **Docs complete:** `PRD.md`, `DESIGN.md`, `GLOSSARY.md`, `AGENTS.md`, `ARCHITECTURE.md`, `TASKS.md`, `JOURNAL.md`, `docs/adr/0001`–`0005`.
- **Env configured:** `backend/.env` (gitignored) has `DATABASE_URL` saved; still needs `OPENROUTER_API_KEY`.

## Next step
Start **Phase 2.1** in `TASKS.md`:
- **Phase 2.1:** Scaffold `backend/` with `uv`, FastAPI `GET /health`, config loader (fails loud on missing env), and `pytest`.
- **Phase 2.2:** Neon Postgres + `pgvector` schema (`cards`, `sources`, `source_messages`, `facts`).
- **Phase 2.3:** Idempotent GitHub REST fetcher + raw text ingest.
- **Phase 2.4:** OpenRouter extraction + verbatim **Evidence Span** offset verification.
