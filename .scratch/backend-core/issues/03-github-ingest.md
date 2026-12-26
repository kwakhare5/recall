# 03: Idempotent GitHub REST fetcher and raw text ingest

**What to build:** An ingest service that persists pasted raw text or fetches full GitHub issue/PR threads via the GitHub REST API (all 4 PR endpoints: main post, conversation comments, non-empty review summaries, and inline code review comments), deduplicating re-imports per **Card** so only unseen messages are returned for extraction.

**Blocked by:** 02 (Neon Postgres + pgvector schema and migration runner)

**Status:** ready-for-agent

- [ ] Parses `github.com/{owner}/{repo}/issues/{number}` and `github.com/{owner}/{repo}/pull/{number}` URLs and rejects invalid URLs clearly.
- [ ] Fetches main post + conversation comments for issues, and all 4 endpoints (main post, conversation comments, review summaries skipping empty bodies, inline code review comments) for PRs, using optional `GITHUB_TOKEN` when present.
- [ ] Follows `Link: rel="next"` pagination (`per_page=100`) and prefixes `external_message_id` by origin (`issue:{id}`, `comment:{id}`, `review:{id}`, `review_comment:{id}`) so IDs never collide.
- [ ] Stores pasted raw text as an immutable **Source** with a single `source_message` (`external_message_id = 'raw'`).
- [ ] Re-importing the same GitHub URL into the same **Card** reuses the existing **Source** row and skips already-imported `external_message_id` values, returning only newly inserted messages; importing the same URL into a different **Card** creates an independent **Source**.
- [ ] Tests cover URL parsing, all 4 PR endpoints, pagination, empty review skipping, raw text persistence, and re-import deduplication using an HTTP boundary fake for GitHub.
