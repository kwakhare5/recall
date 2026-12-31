# Source proof and lineage

Inside a card, users switch between `card` and `lineage` views, resolve conflicts by picking a winner, open any fact's verbatim highlighted source quote, and inspect a lane's chronological claim chain.

## Sub-features

- `card-lineage-view` renders dynamic month ticks derived from fact dates, highlights hovered lanes, and syncs tab state to `?card=<id>&view=lineage`.
- `conflict-resolve-human` resolves a conflict via `POST /conflicts/{groupId}/resolve`, marking the winner `live`, the loser `dead`, and `resolvedBy = human` (`picked by you`).
- `fact-post-commit-controls` supports manual retraction (`POST /facts/{id}/kill`, `retracted by you`), append-only edit (`POST /facts/{id}/edit`, `edited by you` + linked replacement), and server-gated AI undo (`POST /facts/{id}/undo`, shown only when `canUndo === true`, `undone by you`) on both card/conflict rows and source proof.
- `source-proof-verbatim` highlights the exact verbatim substring using verified server offsets (or `body.indexOf(quote)` fallback) and flags mismatches as `unverified`.
- `timeline-chain` renders a lane's facts oldest-first with dead/live/conflict states synced to `?card=<id>&view=timeline&fact=<id>`.

## How to get to it (user POV)

- Open any card in `/app`.
- Click `lineage` toggle inside the card header to see lanes.
- Click a fact claim or its underlined date label to open source proof.
- Click `history` on a replacing fact (or `killed by ...` on a dead fact) to open its timeline.

## Driving it with browser

Preconditions:

- `scripts/doctor.ps1` exits `0`.
- A card exists with at least two facts (ideally a replacement or conflict).

- **Open source proof.** Click a live fact claim on the card. Confirm heading matches the claim, source title/kind renders, and verbatim quote is highlighted with amber background (`bg-amber-bg`) — or displays `unverified quote. exact match not found in source.` if `evidenceVerified` is false.
- **Open lineage view.** Go back to the card and click `lineage`. Confirm lane labels, dots, and dynamic month ticks render at the bottom (no hardcoded `nov`–`feb` when facts span other months).
- **Open timeline view.** Switch back to `card` and click `history` on a fact with a replacement (or open `?card=<id>&fact=<id>&view=timeline`). Confirm entries are ordered oldest first and include `live` / `dead` / `conflict` state cues.
- **Resolve conflict (if present).** Click `keep this` on the winning claim in the `conflicts` panel. Confirm it stays under `true now` and the losing claim moves under `dead` with `picked by you`, persisting after reload.
- **Proof.** Capture screenshots of `source`, `lineage`, and `timeline` views under `.scratch/verify/<run-id>/`.

## Gotchas

- `source-proof-view.tsx` intentionally uses **case-sensitive** exact matching (`body.indexOf(quote)`) to match `backend/app/extract/verify.py`. A case mismatch will not highlight and will show as unverified.
- When a card has `0` facts or no valid dates, `lineage-view.tsx` renders an empty axis without crashing or calling `Date.now()` during render.
