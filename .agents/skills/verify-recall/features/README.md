# Recall verification map

This directory is the maintained source for verifying the user-facing behavior of Recall. Read this index before driving the app, then open the matching feature file as your recipe.

## Baseline preconditions

- Backend API running at `http://127.0.0.1:8000` with `GET /health` returning `200` and `{"status":"ok","db":"ok"}`.
- Frontend UI running at `http://127.0.0.1:3000` with `/` and `/app` returning `200`.
- `backend/.env` defines `DATABASE_URL`, `GEMINI_API_KEY`, and a chat key (`GEMINI_CHAT_API_KEY` or `GROQ_API_KEY`; never print their values).
- Run `scripts/doctor.ps1` and verify `DOCTOR_EXIT=0` before live UI/API driving.
- For zero-cost automated verification without live LLM calls, run `backend/tests/` and `eval/tests/`.

## Driving conventions

- Prefer accessible roles, visible lowercase labels, button text, placeholders, and URL query params (`?card=<id>&fact=<id>&view=timeline`).
- Treat every command and label literally (Recall uses lowercase UI copy except proper nouns/acronyms such as `GitHub`, `API`, `PR`, `URL`).
- Save proof artifacts under `d:\recall\.scratch\verify\<run-id>\` and never delete them during cleanup.
- Never report a skipped entry point or `/` mock preview as proof of the live `/app` backend path.

## Feature entry contract

Each feature file has an H1 title, a short summary paragraph, and four H2 sections in order:
1. `Sub-features`
2. `How to get to it (user POV)`
3. `Driving it with <harness>`
4. `Gotchas`

## Features

- [Landing preview](./landing-preview.md) covers `/` interactive mock card, lineage toggle, conflict resolution, and source proof preview.
- [Cards and search](./cards-and-search.md) covers `/app` recent cards list, search, `Cmd/Ctrl+K`, and creating a card.
- [Add thread and ingest](./add-thread-ingest.md) covers pasting notes or a GitHub URL, extracting proposals, editing/keep-both, and saving.
- [Source proof and lineage](./source-proof-and-lineage.md) covers card view, lineage view, timeline view, conflict resolution, and verbatim highlighting.
- [API and eval harness](./api-and-eval.md) covers direct FastAPI endpoint verification and offline `pytest` / eval checks.
