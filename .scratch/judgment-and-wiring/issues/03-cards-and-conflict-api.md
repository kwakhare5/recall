# 03: Cards and conflict resolution REST API

**What to build:** Expose `GET /cards`, `POST /cards`, `GET /cards/{id}` (with SQL-computed `summary`, `lastUpdated`, and `lastQuote`), and `POST /conflicts/{group_id}/resolve` so clients can manage **Cards** and resolve **Conflicts** non-destructively (`winner -> live`, `loser -> dead`, `resolved_by = 'human'`). Also mark the superseded OpenRouter ADR as superseded by Groq + Gemini.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `POST /cards` creates a **Card** and returns its camelCase representation.
- [x] `GET /cards` lists **Cards** with SQL-computed `summary`, `lastUpdated`, and `lastQuote` (no extra LLM call, handles empty **Cards** cleanly).
- [x] `GET /cards/{id}` returns `{ card, sources, facts }` matching the frontend types, or `404` when missing.
- [x] `POST /conflicts/{group_id}/resolve` validates `winnerFactId` belongs to `group_id`, marks winner `live` (`conflict_group_id = NULL`, `resolved_by = 'human'`), and marks every other **Fact** in that group `dead` (`killed_by_fact_id = winner`, `killed_at = now()`, `conflict_group_id = NULL`, `resolved_by = 'human'`).
- [x] Superseded OpenRouter ADR includes a short note pointing to Groq + Gemini.
- [x] FastAPI integration tests cover create, list, detail, 404, empty card, and human conflict resolution against live Postgres (rolled back).
