# 01: Read-only `GET /cards/{id}/live` endpoint

**What to build:** Add a read-only `GET /cards/{id}/live` endpoint so AI coding agents can ask *"what is true right now?"* for any **Card** and receive **Live** **Facts**, active **Conflicts**, proof fields (`evidenceQuote`, `sourceId`, `sourceUrl`), and `lastUpdated`. Support optional `?lane=` filtering and `?include_dead=true` opt-in.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] `GET /cards/{id}/live` returns `cardId`, `name`, `lastUpdated`, `live`, and `conflicts` (grouped by `conflictGroupId`) for an existing **Card**.
- [ ] Every returned **Fact** includes `evidenceQuote`, `evidenceVerified`, `sourceId`, and `sourceUrl` (nullable when the **Source** has no URL).
- [ ] **Dead** **Facts** are omitted by default and included under `dead` (with `killedByFactId` and `killedDateLabel`) only when `?include_dead=true`.
- [ ] `?lane=<name>` filters `live`, `conflicts`, and (when requested) `dead` to that lane (case-insensitive trimmed match).
- [ ] Returns `404` for invalid UUIDs or missing **Cards**, matching `GET /cards/{id}`.
- [ ] Targeted backend tests pass against the public HTTP interface.
