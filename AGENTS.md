# AGENTS.md - Recall

Global rules: follow `C:\Users\kwakh\.agents\AGENTS.md` first. This file adds project facts and stricter constraints only; do not repeat global rules here.

## What this is
- Decision memory layer for startups, engineering teams, and AI agents: tracks what is **Live**, what is **Dead** (replaced), and what **Conflicts** across project threads, with verbatim source proof.
- Out of scope (v1): live Slack/email sync, auto-writing back to GitHub/Notion, user accounts/teams/permissions, mobile app, voice, and fact merging (see `docs/adr/0001-atomic-facts-no-merge.md`).

## Stack and commands
- Stack: Next.js + Tailwind v4 (`frontend/`), FastAPI + `uv` (`backend/`), Neon Postgres + `pgvector`, Groq / Gemini (chat extraction/judgment) + Google Gemini (`gemini-embedding-001` embeddings). Hosting: Vercel (`frontend/` → `https://recal1.vercel.app`) + Render (`backend/` → `https://recall-backend-6qej.onrender.com`).
- Install:
  - Frontend: `cd frontend; npm install`
  - Backend: `cd backend; uv sync`
- Dev server:
  - Frontend: `cd frontend; npm run dev` (port `3000`)
  - Backend: `cd backend; uv run uvicorn app.main:get_app --factory --host 127.0.0.1 --port 8000` (port `8000`)
- Test:
  - Backend: `cd backend; uv run pytest`
- Lint / typecheck:
  - Frontend: `cd frontend; npm run lint`
- Build:
  - Frontend: `cd frontend; npm run build`
- Env vars needed (names only, no secrets): `DATABASE_URL`, `GEMINI_API_KEY` (embeddings), `GEMINI_CHAT_API_KEY` or `GROQ_API_KEY` (chat), `CHAT_API_URL` (optional), `GITHUB_TOKEN` (optional), `EXTRACTION_MODEL`, `JUDGMENT_MODEL` (optional), `RECALL_API_KEY` / `AUTH_REQUIRED_FOR_READS` / `PROPOSAL_SIGNING_SECRET` / `TRUST_PROXY_HOPS` / `MODEL_PRICING_JSON` (optional, enabled in prod), `NEXT_PUBLIC_API_URL`

## Specialist skills
- Load from `C:\Users\kwakh\.agents\docs\skill-index.md` -> `C:\Users\kwakh\.agents\library\` when working in this repo:
  - UI / styling: `frontend-ui-engineering`, `design-taste-frontend`, `accessibility-engineering`
  - Stack / domain: `vercel-react-best-practices`
- Missing capability: check `C:\Users\kwakh\.agents\skills\`, then `C:\Users\kwakh\.agents\docs\skill-index.md` (`library\`). Only search external skills (`find-skills`) and ask before installing anything.

## Project rules and invariants
- Copy style: Simple, YC-style copy everywhere (all pages, whole project): use short, plain sentences and limited words so any visitor understands it in seconds. No unnecessary jargon, model names, internal flags, or dense technical terms unless essential.
- Domain vocabulary: follow `GLOSSARY.md` (**Card**, **Source**, **Fact**, **Lane**, **Judgment**, **Live**, **Dead**, **Conflict**, **Evidence Span**).
- Data / domain contracts:
  - Facts are strictly atomic and never merged or auto-deleted. Dead facts stay with the date they died and, when replaced, `killed_by_fact_id` (human retractions may leave `killed_by_fact_id` null).
  - Every **Evidence Span** must match its **Source** verbatim so character offsets are verified server-side; mismatches are flagged `unverified`.
  - When a **Judgment** is uncertain between two clashing **Facts**, mark both **Conflict** and show both — never guess.
  - Human conflict resolution marks the losing **Fact** **Dead** with `killed_by` and `resolved_by = human`.
  - Re-importing a GitHub URL only extracts *new* comments (idempotent by `source_url` + message IDs).
- UI casing rule (see `DESIGN.md`): lowercase for our own UI labels, buttons, and copy; original capitalization for proper nouns, product names, and technical terms (`GitHub`, `API`, `PR`, `URL`, `Redis`, `Postgres`, `JWT`, etc.).
- Error / missing-env behavior: fail loud on missing `DATABASE_URL`, `GEMINI_API_KEY`, or chat key (`GEMINI_CHAT_API_KEY` / `GROQ_API_KEY`).

## Verification
- Automated checks: `cd frontend; npm run build`, `npm run lint`, and `cd backend; uv run pytest`.
- Exercise changed behavior directly and report exact commands and output.

## Project stops
- Never commit `.env` files, API keys, or real tokens.
- Ask before running paid bulk eval runs (e.g., full 35–40 thread benchmark).

## Folder map and doc map
- `frontend/`: Next.js app — `/` landing preview, `/app` live UI backed by the API
- `backend/`: FastAPI service, DB schema, GitHub REST fetcher, chat extraction & judgment, read-only MCP server
- `eval/`: 35–40 thread public GitHub benchmark harness and labeled dataset
- Docs present: `PRD.md`, `DESIGN.md`, `GLOSSARY.md`, `ARCHITECTURE.md`, `TASKS.md`, `JOURNAL.md`, `docs/adr/`
