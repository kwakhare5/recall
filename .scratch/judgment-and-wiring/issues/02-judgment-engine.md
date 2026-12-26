# 02: Conservative Groq judgment engine

**What to build:** Build the `judge` engine that compares a candidate **Fact** against its retrieved neighbors using Groq (`JUDGMENT_MODEL` falling back to `EXTRACTION_MODEL`) and assigns `kill`, `confirm`, `conflict`, or `unrelated` with strict conservative rules (unsure always becomes `conflict`).

**Blocked by:** 01: Gemini embeddings and Card-scoped candidate lookup

**Status:** done

- [x] When candidate lookup returns 0 matches, `judge` returns `unrelated` immediately with zero LLM calls.
- [x] When >= 1 match is returned, `judge` makes one Groq chat call per candidate **Fact** requesting strict JSON (`judgment`, `target_fact_id`, `reason`).
- [x] Prompt instructs conservative rules: `kill` only when explicitly superseded; any ambiguity or missing authority returns `conflict`.
- [x] If the model returns a `target_fact_id` not present in the retrieved candidates, the judgment fails safe to `conflict` pointing to the top candidate (never guesses a kill).
- [x] Tests cover zero-candidate skip, `kill` / `confirm` / `conflict` / `unrelated` parsing, and malformed/unknown-target safeguards using `httpx.MockTransport`.
