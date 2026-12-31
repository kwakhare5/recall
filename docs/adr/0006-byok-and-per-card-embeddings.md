# Stateless BYOK and per-Card embedding models

> **Current status (2026-12-31):** Self-host env-var swapping (`CHAT_API_URL`, `EXTRACTION_MODEL`, `JUDGMENT_MODEL`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`) and `(embedding_model, embedding_dim)` tagging on `facts` and `embedding_cache` are live. Per-request BYOK headers, a UI key/model drawer, non-Gemini embedding providers, and a per-**Card** lock column on `cards` are deferred post-v1.

In v1, Recall has no accounts, teams, or encrypted key vault. Teams and AI agents bring their own keys in two ways only: **self-host env vars** or **per-request headers** (never stored in Postgres).

Chat models (extraction and **Judgment**) can vary per request. Each **Card** locks one embedding model (`embedding_model` + `embedding_dim`, defaulting to Gemini `1536`-dim) and only searches **Facts** embedded by that same model. Switching a **Card**'s embedding model requires a one-time re-embed of that **Card**.

## Considered Options

- **Store encrypted team keys in Postgres:** Deferred to v2 because v1 explicitly excludes auth, accounts, and teams.
- **Allow arbitrary embedding models per request inside one Card:** Rejected because vectors from different models cannot be compared safely in `pgvector` and would silently break similarity search.
- **Lock one global embedding model forever:** Rejected because Recall is an independent memory layer and self-hosters/teams may need their own embedding provider.
