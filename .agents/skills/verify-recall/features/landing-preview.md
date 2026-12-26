# Landing preview

The `/` landing page shows Recall's warm-paper editorial layout and an interactive preview of a card, its lineage swimlanes, conflict resolution, and verbatim source proof using local mock data.

## Sub-features

- `landing-render` loads `/` with the hero, how-it-works steps, preview card, source proof, and eval section.
- `landing-lineage-toggle` switches the preview card between `card` and `lineage` modes.
- `landing-conflict-resolve` marks one conflicting preview claim live and the other dead locally.
- `landing-cta-nav` routes `open recall` links to `/app`.

## How to get to it (user POV)

- Open `http://127.0.0.1:3000/` in a browser.
- Click `see the eval` or `how it works` in the header/hero to jump to page sections.
- Click `open recall` in the header, hero, or bottom CTA to open `/app`.

## Driving it with browser

Preconditions:

- Frontend is running at `http://127.0.0.1:3000/`.
- No backend API is strictly required for `/` mock previews.

- **Open landing page.** Navigate to `http://127.0.0.1:3000/`. Confirm heading `the memory layer that forgets on purpose.` and the embedded preview card render with warm canvas background (`#faf9f5`).
- **Switch to lineage.** Click button `lineage` inside the preview card. Confirm horizontal lane rows and bottom month ticks render without overlapping labels.
- **Resolve preview conflict.** Switch back to `card` and click `keep this` on one conflicting claim in the `conflicts` amber panel. Confirm the amber panel disappears and the losing claim moves under `dead` with strikethrough and `picked by you`.
- **Inspect source proof.** Scroll to `source proof` section. Confirm the quoted sentence has an amber highlight wash (`bg-amber-bg`).
- **Navigate to app.** Click `open recall`. Confirm the URL changes to `/app`.
- **Proof.** Capture a screenshot of `/` and the `lineage` toggle state under `.scratch/verify/<run-id>/landing-*.png`.

## Gotchas

- `/` uses `frontend/src/lib/mock-data.ts`, not the live Postgres database. Passing here never proves `/app` or the backend API works.
- Clicking a fact row in the landing preview routes to `/app?card=<mock-id>&fact=<mock-id>`, which will fail to load from a real database unless that card ID exists.
- Design rule check: UI labels must stay lowercase (proper nouns/acronyms like `GitHub`, `API`, `PR`, `URL` keep natural casing) with no decorative green/blue/purple/red.
