# 03: Review label cleanup and doc sync

**What to build:** Remove `human`/`ai` review split labels from eval messages/notes and the landing page (`/`) so numbers and notes simply use `review`, while keeping `resolved_by` intact in Postgres for **Conflict** resolution history. Update `ARCHITECTURE.md` and `TASKS.md` to reflect the new agent endpoint and **MCP** server.

**Blocked by:** 01: Read-only `GET /cards/{id}/live` endpoint, 02: Thin read-only MCP server

**Status:** ready-for-agent

- [ ] Eval validation/draft notes use plain `review` wording with no `human`/`ai` split labels on numbers.
- [ ] Landing page (`/`) eval copy uses plain `review` wording (no `human`/`ai` split labels) and keeps honest plan status (no fake/draft numbers).
- [ ] `facts.resolved_by` and `POST /conflicts/{group_id}/resolve` remain unchanged (`ADR 0005`).
- [ ] `ARCHITECTURE.md` and `TASKS.md` document `GET /cards/{id}/live` and the read-only **MCP** server accurately.
- [ ] Eval offline tests and frontend `npm run lint` + `npm run build` pass.
