# Route LLM and embedding calls through OpenRouter *(superseded)*

> **Superseded (Phase 2):** Replaced by **Groq** (`GROQ_API_KEY`, OpenAI-compatible chat endpoint) for extraction/judgment and **Google Gemini** (`GEMINI_API_KEY`, `gemini-embedding-001` at `1536` dims) for embeddings. OpenRouter's free tier capped at `50 RPD` without `$10` credit history and shared free pools frequently returned `429`.

Original decision: All chat and embedding calls used OpenRouter behind a single `OPENROUTER_API_KEY` to keep the 100-thread benchmark on one client.

## Considered Options

- **Direct per-provider SDKs / keys:** Re-adopted for zero-cost reliability — Groq provides fast free chat inference (`100 RPD`) and Gemini provides free `1536`-dim embeddings matching the existing Postgres `vector(1536)` column.
