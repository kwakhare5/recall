# 02: Thin read-only MCP server

**What to build:** Add a lightweight stdio **MCP** server wrapping Recall's HTTP API (`RECALL_API_URL`, default `http://localhost:8000`) with three read-only tools — `list_cards`, `get_live_facts`, and `get_card` — so local AI coding agents (Cursor, Claude Code, Antigravity) can query Recall memory without database credentials.

**Blocked by:** 01: Read-only `GET /cards/{id}/live` endpoint

**Status:** ready-for-agent

- [ ] Adds the `mcp` dependency (new dep approved with spec "go").
- [ ] Exposes read-only MCP tools `list_cards`, `get_live_facts(card_id, lane=None, include_dead=False)`, and `get_card(card_id)`.
- [ ] Calls only `RECALL_API_URL` over HTTP (`httpx`); does not import Postgres/DB code or require `DATABASE_URL` or LLM API keys.
- [ ] Returns clear, actionable errors when the API returns non-2xx or is unreachable.
- [ ] Unit/boundary tests verify tool calls, query params, and error handling without mocking project logic.
