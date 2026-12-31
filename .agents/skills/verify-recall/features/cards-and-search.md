# Cards and search

The `/app` home view lists recent cards, filters them by search query, supports `Cmd/Ctrl+K` focus, and lets a user create a new project card persisted in Postgres.

## Sub-features

- `cards-list` loads existing cards from `GET /cards` (cached with TanStack Query) and displays empty-state form when none exist.
- `cards-search` filters cards locally and searches facts across all cards via `GET /search?q=...` (zero-cost FTS by default; opt-in `?semantic=true` hybrid RRF), showing a `matching facts` list that opens source proof directly.
- `cards-shortcut` focuses the search input on `Cmd+K` / `Ctrl+K`.
- `cards-create` creates a new card via `POST /cards` and syncs the URL (`?card=<id>&view=card`).

## How to get to it (user POV)

- Navigate to `http://127.0.0.1:3000/app` or click `open recall` from `/`.
- Click `new card` (or use the `create your first card` form when the database is empty).
- Click the top-left `recall` logo while inside a card to return to the `/app` home list.

## Driving it with browser

Preconditions:

- `scripts/doctor.ps1` exits `0`.
- Backend and frontend are running on `127.0.0.1:8000` and `127.0.0.1:3000`.

- **Open workspace.** Navigate to `http://127.0.0.1:3000/app`. Confirm the search input renders and either `recent` cards or `create your first card` appears with no amber error banner.
- **Create card.** Fill `card name (e.g. auth rewrite)` with `verify-card-<run-id>`, optionally fill `optional short description` with `smoke test`, and click `new card`. Confirm the card view opens with heading `verify-card-<run-id>`.
- **Confirm persistence.** Reload the page or open `http://127.0.0.1:3000/app`. Confirm `verify-card-<run-id>` appears in `recent` (and in `GET http://127.0.0.1:8000/cards`).
- **Search and open.** Type `verify-card-<run-id>` into the search bar and press `Enter`. Confirm it filters down to that card and opens it.
- **Keyboard shortcut.** Return home or open a card, press `Ctrl+K` (Windows/Linux) or `Cmd+K` (macOS). Confirm focus moves into the search input.
- **Proof.** Capture a screenshot of the created card and the JSON output from `GET /cards` under `.scratch/verify/<run-id>/`.

## Gotchas

- Recall has no delete-card endpoint yet. Avoid creating many junk cards on a production database; reuse one card or run destructive checks via `backend/tests/test_api_cards.py` or `npm run test:e2e` (which rolls back automatically).
- Browser calls go through the server-side proxy `/api/recall/[...path]`; when `RECALL_API_KEY` is set, the proxy attaches it without exposing secrets in client bundles.
- Error banners use amber styling (`bg-amber-bg`, `text-amber-text`) per `DESIGN.md` — look for amber alerts when diagnosing failed fetches.
