# 04: Scorer and failure report

**What to build:** A scorer and reporting CLI under `eval/` that matches predicted **Facts** against gold answer-key **Facts**, computes the headline metrics per setup, and writes a concise comparison table plus a detailed per-failure log for human inspection.

**Blocked by:** 02 (Answer-key schema and 20-thread pilot draft), 03 (In-memory replay and eval runner)

**Status:** ready-for-agent

- [ ] Matches predicted facts to gold facts primarily by `source_message_id` and resolves claim equivalence via a pluggable matcher (deterministic rule matcher for offline tests + logged LLM matcher for real runs).
- [ ] Computes **Live facts kept**, **Live facts wrongly killed** (headline metric), **Conflicts caught**, **Unverified evidence rate**, average latency, and estimated token/cost summary per setup.
- [ ] Emits `summary.md` (side-by-side comparison table) and `failures.md` (every wrong kill, missed live fact, missed conflict, and unverified span with source message context and model reason).
- [ ] Verified with offline `pytest` tests covering exact metric math, conflict preservation, and wrong-kill accounting.
