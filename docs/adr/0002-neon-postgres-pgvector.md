# Use Neon Postgres with pgvector from day one

Recall stores relational **Facts**, **Sources**, **Evidence Spans**, and vector embeddings in a single Neon Postgres database with `pgvector`, instead of starting on SQLite and migrating later. This keeps one schema across local development and deployment while supporting similarity lookup for **Judgments** as soon as it is wired.

## Considered Options

- **Start on local SQLite:** Dropped to avoid a mid-project migration and missing `pgvector` support when building the **Judgment** pipeline.
