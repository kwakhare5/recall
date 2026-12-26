# Spec — Phase 4: Public GitHub Eval (Proof)

**Status:** ready-for-agent
**Tracker:** `.scratch/public-github-eval/`

## Problem Statement

Recall's core claim is that it keeps what is true (**Live**), records what was replaced (**Dead**), surfaces ambiguity (**Conflict**), and almost never kills a **Live** decision by mistake. Right now that claim is unproven on real, messy conversations. Without a reproducible benchmark on real public GitHub threads with human-verified answer keys, we cannot trust Recall's judgment rules or publish honest numbers on `/`.

## Solution

Build an isolated evaluation harness under `eval/` that:
1. Freezes real public GitHub issue/PR threads locally so runs are 100% reproducible.
2. Stores a human-verified answer key of end-of-thread **Facts** (`live`, `dead`, `conflict`) linked to exact source messages.
3. Replays each thread chronologically message-by-message through Recall (in memory, without touching Neon Postgres) and compares it against a simple cheap baseline prompt and a simple frontier baseline prompt.
4. Scores every setup on **Live facts kept**, **Live facts wrongly killed** (headline metric), **Conflicts caught**, **Unverified evidence rate**, latency, and token/cost estimates — with full per-failure logs.
5. Gates scaling behind a **20-thread pilot** before expanding to **100 threads** and running the final 3-way proof benchmark.

## User Stories

1. As a builder, I want real public GitHub issue/PR threads saved as frozen local JSON files, so that every benchmark run sees the exact same messages without re-fetching or hitting GitHub rate limits.
2. As a builder, I want a candidate-label drafting script for my frozen threads, so that hand-labeling 20 (then 100) threads is fast while I still review and lock every final `live` / `dead` / `conflict` label myself.
3. As a builder, I want the eval harness to run completely in memory using cosine similarity, so that running benchmarks never pollutes my live Neon Postgres database.
4. As a builder, I want each frozen thread replayed chronologically one message at a time through Recall, so that later comments properly judge earlier comments within the same thread.
5. As a builder, I want to compare Recall against a cheap simple-prompt baseline and a frontier simple-prompt baseline on the exact same threads, so that I can prove whether Recall achieves near-frontier safety at lower cost.
6. As a builder, I want predicted **Facts** matched to gold answer-key **Facts** by exact source message ID plus semantic claim equivalence, so that small wording differences do not create fake errors.
7. As a builder, I want every wrong kill, missed live fact, missed conflict, and unverified **Evidence Span** logged with its source message and model reason, so that I can inspect real mistakes and improve prompts with evidence.
8. As a builder, I want a hard stop after the 20-thread pilot, so that I can verify label quality and inspect failures before spending time or API budget on 100 threads.
9. As a builder, I want the final 100-thread run to accept a configurable frontier model key when I am ready, so that the pilot can run today using only my existing Groq and Gemini keys.
10. As a builder, I want machine-readable JSON results and a concise Markdown summary table per run, so that Phase 5 can publish honest numbers directly on `/`.

## Implementation Decisions

- **Frozen thread fixtures:** Reuse Recall's existing GitHub REST fetcher to download public issue/PR threads once and serialize normalized messages (`external_message_id`, `author`, `posted_at`, `body`, `url`, `title`) into local JSON files under `eval/data/threads/`.
- **Answer-key contract:** Store one answer-key JSON per thread under `eval/data/labels/` recording whether it is `draft` or `verified`, plus gold **Facts** (`id`, `source_message_id`, `claim`, `lane`, `status`: `live`/`dead`/`conflict`, `killed_by_id` when `dead`, `conflict_group_id` when `conflict`, `evidence_quote`). Only `verified` answer keys count in official benchmark totals.
- **Isolated in-memory runner:** Reuse `extract_facts`, `verify_evidence_span`, `embed_text`, and `judge_fact` directly. Store committed eval **Facts** and their Gemini embeddings in an in-memory list and rank neighbors with exact cosine similarity (same threshold/top-k contract as `pgvector` lookup). Never write to Neon Postgres.
- **Chronological replay:** Replay each frozen thread message-by-message in `posted_at` order. After extracting and judging facts for message `N`, commit them into the in-memory store before processing message `N + 1`. This avoids the same-batch blind spot where intra-thread facts cannot see each other.
- **Baseline runners:** Implement two simple single-shot baselines (no Recall strict judgment rules, no vector lookup) using configurable OpenAI-compatible/provider endpoints:
  - Cheap baseline (e.g., smaller/faster Groq model or configured baseline model)
  - Frontier baseline (configured via env vars when available; gracefully skipped/flagged in pilot mode if no frontier key is present)
- **Scoring & matching:** Match each predicted **Fact** to gold **Facts** primarily on `source_message_id`, then resolve claim equivalence via a deterministic matcher hook (LLM-assisted matcher with logged match decisions so humans can audit). Compute per-setup metrics:
  - **Live facts kept** (matched gold `live` facts still `live` / total gold `live`)
  - **Live facts wrongly killed** (matched gold `live` facts marked `dead` / total gold `live` — headline metric)
  - **Conflicts caught** (gold `conflict` groups where both sides stay `conflict` or `live` rather than one wrongly killed)
  - **Unverified evidence rate** (`evidence_verified = false` / total predicted facts)
  - **Latency & token/cost summary**
- **Two-stage pilot gate:** Stage 1 delivers the harness + 20 pilot threads + failure report and stops. Stage 2 (expanding to 100 threads + full 3-way run with a frontier key) requires explicit user approval after reviewing the pilot.

## Testing Decisions

- **Unit tests (offline, no paid API calls):** Test fixture serialization/validation, answer-key schema checks (`verified` gate, valid `source_message_id` references, `killed_by_id` integrity), in-memory cosine similarity ranking, chronological replay state transitions (`kill` / `confirm` / `conflict` / `unrelated`), and scorer metric math including wrong kills and conflicts caught.
- **Prior art:** Follow existing `backend/tests/` style (pure Python `pytest`, injected HTTP boundary fakes where needed, never mocking internal logic).
- **Smoke run:** Verify the end-to-end CLI on 1–2 frozen threads before running the full 20-thread pilot.

## Out of Scope

- Modifying Recall's production Postgres schema or `/app` UI.
- Fixing the same-batch ingestion blind spot in `backend/app/api/ingest.py` (track separately after pilot results).
- Running the paid 100-thread bulk benchmark without explicit user approval.
- Publishing eval numbers to `/` (that belongs to Phase 5).
- Adding a new frontend page for eval results.

## Further Notes

- Check `backend/.env` before running the frontier baseline: currently only `GROQ_API_KEY`, `GEMINI_API_KEY`, and `GITHUB_TOKEN` are set.
- Pilot candidate threads should come from real public repos with genuine decision changes (e.g., FastAPI, Next.js, Pydantic, LangChain, Python PEPs).
- Keep all generated run outputs and raw failure logs under `eval/results/` (gitignored or small summaries only).
