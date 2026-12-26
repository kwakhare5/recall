# 05: Wire /app frontend to live backend API

**What to build:** Connect `/app` to the live FastAPI backend (`NEXT_PUBLIC_API_URL`) so users can create **Cards**, start cleanly from an empty database state, import raw text or GitHub URLs, review and commit judged proposals (including `conflict` and `keep both`), and resolve **Conflicts** without mock data.

**Blocked by:** 04: Ingest and commit REST API with server-side verification

**Status:** done

- [x] Add a typed API client using `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`) for all Phase 3 endpoints.
- [x] Extend `ProposedFact` with `sourceId`, `sourceMessageId`, `date`, `evidenceStart`, `evidenceEnd`, `evidenceVerified`, and optional `reason`.
- [x] `/app` loads real **Cards** from `GET /cards` and shows a clean empty state with a `new card` action when 0 **Cards** exist (no auto-seeded mock data).
- [x] Add-thread flow submits to `POST /cards/{id}/ingest`, renders real **Judgments** (including `conflict` and `unverified` badges), and commits accepted proposals via `POST /cards/{id}/commit`.
- [x] Conflict resolution calls `POST /conflicts/{group_id}/resolve` and refreshes **Card** state from the server.
- [x] UI keeps `DESIGN.md` casing rules (lowercase UI labels, original casing for proper nouns) and shows clear inline loading/error states when the backend fails or is unreachable.
- [x] `cd frontend; npm run lint; npm run build` passes cleanly.
