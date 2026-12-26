# 02: Neon Postgres + pgvector schema and migration runner

**What to build:** An idempotent numbered SQL migration runner and initial schema migration (`0001_initial.sql`) enabling `pgvector` and creating `cards`, `sources`, `source_messages`, and `facts` with `psycopg` v3 configured for Neon's `-pooler` connection URL (`prepare_threshold=None`).

**Blocked by:** 01 (Backend scaffold, env guard, and DB-backed health check)

**Status:** ready-for-agent

- [ ] `CREATE EXTENSION IF NOT EXISTS vector;` runs cleanly and migrations are tracked in `schema_migrations` so re-running is a no-op.
- [ ] Postgres connections use `prepare_threshold=None` so a single Neon `-pooler` `DATABASE_URL` works safely in transaction mode.
- [ ] All tables use `uuid` primary keys (`gen_random_uuid()`).
- [ ] `sources` enforces a partial unique constraint on `(card_id, url)` where `url IS NOT NULL`.
- [ ] `source_messages` enforces a unique constraint on `(source_id, external_message_id)`.
- [ ] `facts` includes `embedding vector(1536)`, enforces `source_message_id NOT NULL`, and has a `CHECK` constraint ensuring `evidence_start` and `evidence_end` are both `NULL` when `evidence_verified = false` and both non-`NULL` when `true`.
- [ ] `0001_initial.sql` is applied to the configured Neon DB and verified idempotent (confirming tables, `vector` extension, and constraints exist).
