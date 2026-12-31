<p align="center">
  <img src="frontend/public/assets/mark.svg" alt="Recall logo" width="80" height="80">
</p>

<h1 align="center">Recall</h1>

<p align="center"><b>Decision memory for startups and AI agents. See what is true now, what was replaced, and where two facts conflict.</b></p>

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
- **Add threads:** Paste notes or public GitHub issue/PR URLs; re-importing skips comments already saved.
- **Review:** Edit pulled facts inline, accept/skip them, or keep both when you disagree with a replacement.
- **Conflicts:** When two claims clash and the answer is unclear, both stay visible until someone picks the winner.
- **Source proof & history:** Click any **Fact** to see its exact quote highlighted in the original **Source**, or open its **Lineage** row and **Timeline** chain.

## Architecture

```mermaid
flowchart LR
    U["User"] --> FE["Next.js Web App (Vercel)"]
    A["AI Agent"] -->|"read-only / MCP"| LIVE["GET /cards/:id/live"]

    subgraph BE["FastAPI Backend (Render)"]
        API["REST API (/cards, /ingest, /commit, /resolve)"]
        ING["Ingest (notes + parallel GitHub PR fetch)"]
        EXT["Extract + Verify (chunks of 2, verbatim spans)"]
        JDG["Judge (0.65 cutoff, quote + kind, parallel groups)"]
        CMT["Commit (batched reads, atomic facts)"]
    end

    FE -->|"HTTP JSON"| API
    LIVE --> DB
    API --> ING
    ING -->|"new messages"| EXT
    EXT -->|"candidate facts"| JDG
    JDG -->|"stateless proposals"| FE
    FE -->|"reviewed facts"| CMT

    ING <-->|"REST (idempotent)"| GH["GitHub Issues & PRs"]
    EXT <-->|"chat JSON"| LLM["Groq / Gemini (chat)"]
    JDG <-->|"batchEmbedContents"| EMB["Gemini Embeddings"]
    JDG <-->|"chat JSON"| LLM
    JDG -->|"one read (neighbors)"| DB
    CMT --> DB[("Neon Postgres + pgvector")]
```

- **Ingest:** Skips already-seen GitHub message IDs and fetches PR comments, reviews, and review comments in parallel.
- **Extract & verify:** Processes messages in chronological chunks (`EXTRACTION_BATCH_SIZE`, default `2`), keeps meaningful `[bot]` review/fix claims, and checks every quote verbatim against its message body.
- **Judge:** Embeds all claims in one batch, loads candidate neighbors in one closed DB read (`>= 0.65`), and judges independent groups in parallel as `kill`, `confirm`, `conflict`, or `unrelated`.
- **Commit:** Never deletes or merges **Facts**; unsure clashes stay **Conflict** until a human picks the winner.

## Rules

See [AGENTS.md](AGENTS.md) for full project rules. Key invariants: atomic facts (never merged or deleted), verbatim quotes verified server-side, uncertain clashes marked **Conflict**, and idempotent GitHub re-imports.

## Status

| Area | State |
|---|---|
| Phase 1 — Frontend & docs (`/` preview, `/app` UI, `DESIGN.md`, ADRs) | Done |
| Phase 2 — Backend core & Neon Postgres (`pgvector`, GitHub ingest, extract + verify) | Done |
| Phase 3 — Judgment engine & API wiring | Done |
| Phase 4 — Public GitHub tests (`36` threads frozen: `20` verified + `16` drafts; `23/36` baseline scored) | In progress |
| Phase 5 — Read-only agent API (`GET /cards/{id}/live`) & stdio MCP live; publish final numbers pending | In progress |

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
`DATABASE_URL`, `GEMINI_API_KEY` (embeddings), `GEMINI_CHAT_API_KEY` or `GROQ_API_KEY` (chat), `CHAT_API_URL` (optional), `GITHUB_TOKEN` (optional), `EXTRACTION_MODEL`, `NEXT_PUBLIC_API_URL`.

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
