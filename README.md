<p align="center">
  <img src="frontend/public/assets/mark.svg" alt="Recall logo" width="80" height="80">
</p>

<h1 align="center">Recall</h1>

<p align="center"><b>Decision memory layer that tracks what is Live, what is Dead, and what Conflicts — with verbatim source proof.</b></p>

<p align="center">
  <a href="https://recal1.vercel.app"><img src="https://img.shields.io/badge/Demo-recal1.vercel.app-000000?style=flat-square" alt="Demo"></a>
  <a href="https://recall-backend-6qej.onrender.com/health"><img src="https://img.shields.io/badge/API-Render-46E3B7?style=flat-square&logo=render&logoColor=black" alt="API"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Next.js%2016-000000?style=flat-square&logo=nextdotjs&logoColor=white" alt="Next.js">
  <img src="https://img.shields.io/badge/React%2019-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React">
  <img src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript">
  <img src="https://img.shields.io/badge/Tailwind%20CSS-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" alt="Tailwind CSS">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Python%203.11+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Groq-F55036?style=flat-square" alt="Groq">
  <img src="https://img.shields.io/badge/Gemini-8E75B2?style=flat-square&logo=googlegemini&logoColor=white" alt="Gemini">
  <img src="https://img.shields.io/badge/Vercel-000000?style=flat-square&logo=vercel&logoColor=white" alt="Vercel">
</p>

## What it does

- **Cards & search:** Create Cards for projects or topics and jump across them with `Cmd/Ctrl+K`.
- **Thread ingest:** Paste notes or public GitHub issue/PR URLs; re-importing skips already-seen messages.
- **Human review:** Edit extracted claims inline, accept/skip proposals, or override replacements with `keep both`.
- **Conflict resolution:** When two claims clash and judgment is uncertain, both stay flagged as **Conflict** until a human picks the winner.
- **Source proof & lineage:** Click any **Fact** to see its exact verbatim quote highlighted in the original **Source**, or inspect its **Lineage** swimlane and **Timeline** chain.

## How it works

```
Next.js (/app) -> FastAPI backend -> Groq (extract + judge)
                        |          -> Gemini (embeddings)
                 Neon Postgres
                  (pgvector)
```

## Rules that never move

- Facts are strictly atomic and never merged or auto-deleted (`dead` facts keep `killed_by_fact_id` and date).
- Every **Evidence Span** must match its **Source** verbatim; mismatches are flagged `unverified`.
- Uncertain judgment between clashing **Facts** marks both **Conflict** — never guessed.
- Re-importing a GitHub URL only extracts new comments (idempotent by `source_url` + message IDs).
- Missing `DATABASE_URL`, `GROQ_API_KEY`, or `GEMINI_API_KEY` fails loudly at startup.

## Status

| Area | State |
|---|---|
| Phase 1 — Frontend & docs (`/` preview, `/app` UI, `DESIGN.md`, ADRs) | Done |
| Phase 2 — Backend core & Neon Postgres (`pgvector`, GitHub ingest, extract + verify) | Done |
| Phase 3 — Judgment engine & API wiring | Done |
| Phase 4 — Public GitHub eval (20/20 threads frozen, 14/20 draft labels) | In progress |
| Phase 5 — Agent read-only API (`GET /cards/{id}/live`) & publish proof | Not started |

## Run it

```powershell
# Backend
cd backend
uv sync
uv run python -m app.db
uv run uvicorn app.main:get_app --factory --host 127.0.0.1 --port 8000

# Frontend
cd frontend
npm install
npm run dev
```

Required env vars (names only; see `backend/.env.example`):
`DATABASE_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `GITHUB_TOKEN` (optional), `EXTRACTION_MODEL`, `NEXT_PUBLIC_API_URL`.

## Tests

```powershell
cd backend
uv run pytest -q
uv run pytest ..\eval\tests -q

cd ..\frontend
npm run lint
npm run build
```

Verification walkthrough: [`.agents/skills/verify-recall/SKILL.md`](.agents/skills/verify-recall/SKILL.md).

## Docs

[PRD.md](PRD.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [DESIGN.md](DESIGN.md) · [GLOSSARY.md](GLOSSARY.md) · [TASKS.md](TASKS.md) · `docs/adr/`
