# 03: In-memory replay and eval runner

**What to build:** An isolated benchmark runner under `eval/` that replays each frozen thread chronologically message-by-message through Recall (`extract_facts`, `verify_evidence_span`, `embed_text`, `judge_fact`) using an in-memory cosine similarity store, alongside simple single-shot baseline runners (cheap model + optional frontier model).

**Blocked by:** 01 (Fetch and freeze public GitHub threads)

**Status:** ready-for-agent

- [ ] In-memory vector store ranks `live` and `conflict` facts using cosine similarity with the same `top_k` and `min_similarity` defaults as Recall's `pgvector` lookup, without connecting to Neon Postgres.
- [ ] Replays thread messages one at a time in chronological order so later messages judge earlier facts from the same thread.
- [ ] Runs cheap baseline and frontier baseline using simple single-shot prompts on the exact same frozen thread text; skips frontier cleanly with a clear notice if no frontier API key is configured.
- [ ] Saves raw per-thread predictions, latency, and token usage to `eval/results/<run-id>/`.
- [ ] Verified with offline `pytest` tests covering cosine similarity ranking, chronological `kill`/`confirm`/`conflict`/`unrelated` state transitions, and output serialization.
