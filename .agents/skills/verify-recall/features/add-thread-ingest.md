# Add thread and ingest

From a card, a user can add a pasted note or a public GitHub issue/PR URL, extract atomic proposed facts via the backend, edit claims or toggle `keep both` on replacements, and commit accepted facts.

## Sub-features

- `ingest-note` streams pasted raw text through `POST /cards/{id}/ingest/stream` (keeping `POST /cards/{id}/ingest` intact for REST/MCP) with live lowercase stage progress (`fetching` → `extracting` → `embedding` → `judging` → `done` plus `event: timing`) and renders proposal rows.
- `ingest-github-idempotent` re-importing a GitHub URL skips already-seen messages (using conditional `If-None-Match`/`304`/`since` and content hashes) and returns `0` new proposals when nothing changed.
- `proposal-edit` lets the user edit a proposed claim inline (`fix` → `done`) or toggle `accept` / `accepted`.
- `proposal-keep-both` lets the user override an AI `kill` replacement via `keep both`.
- `commit-persist` commits accepted proposals via `POST /cards/{id}/commit` with server-side verbatim span verification (and HMAC-SHA256 `proposalToken` verification when `PROPOSAL_SIGNING_SECRET` is set).

## How to get to it (user POV)

- Click the top-right `add thread` button in `/app`.
- Select the target card in `adding to` if multiple cards exist.

## Driving it with browser

Preconditions:

- `scripts/doctor.ps1` exits `0`.
- Target card exists (prefer a dedicated verification card).
- Note: live extraction calls the chat API (Gemini/Groq) and Gemini embeddings (incurs quota/cost). For zero-cost testing, run `uv run pytest tests\test_api_ingest_commit.py -q` in `backend/`.

- **Open add thread.** Click `add thread`. Confirm heading `add a thread` and textarea placeholder `paste meeting notes, Slack messages, or an email thread...` appear.
- **Extract from note.** Paste a short decision note (e.g. `We switched auth to session cookies instead of JWTs.`) and click `extract facts`. Confirm proposal rows appear under `<n> facts found` (or `no new facts found`).
- **Edit or toggle.** Click `fix` on a proposal, tweak the text, click `done`. If a `replaces` amber pill appears, toggle `keep both` and `undo keep both` to verify both states render.
- **Save proposals.** Click `+ save <n> fact(s)`. Confirm navigation returns to the card view and the saved claim appears under `true now`.
- **Confirm persistence.** Reload the card URL (`?card=<id>`) or inspect `GET /cards/{id}`. Confirm the fact and its `evidenceVerified` flag persist.
- **Proof.** Capture screenshot of proposal review + resulting card view under `.scratch/verify/<run-id>/`.

## Gotchas

- `extract facts` and `save` both call external APIs (chat API + Gemini embeddings) on the live server. Never run bulk loops of threads through the UI without explicit approval.
- Re-importing the exact same GitHub URL returns `no new facts found` with `skipped <n> already-imported GitHub message(s).` — that is expected idempotent behavior, not an error.
- Server always re-verifies `evidenceQuote` verbatim against the stored message body; client-supplied offsets are ignored.
