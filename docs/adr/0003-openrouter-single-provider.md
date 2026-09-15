# Route LLM and embedding calls through OpenRouter

All chat and embedding calls (default fast model, frontier benchmark model, and vector embeddings) use OpenRouter behind a single `OPENROUTER_API_KEY`. This keeps the 100-thread cheap-vs-frontier evaluation on one uniform client without juggling separate vendor SDKs and keys.

## Considered Options

- **Direct per-provider SDKs:** Deferred because managing separate keys and clients adds friction for the model comparison benchmark.
