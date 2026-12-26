# 02: Answer-key schema and 20-thread pilot draft

**What to build:** A strict answer-key schema and validation CLI under `eval/` plus a drafting script that generates initial candidate `live` / `dead` / `conflict` labels for each frozen pilot thread as `status: draft` so the user can review, edit, and mark each file `verified`.

**Blocked by:** 01 (Fetch and freeze public GitHub threads)

**Status:** ready-for-agent

- [ ] Validates each answer-key JSON (`eval/data/labels/<slug>.json`) for required fields: `review_status` (`draft` / `verified`), gold facts (`id`, `source_message_id`, `claim`, `lane`, `status`, `evidence_quote`), `killed_by_id` on `dead` facts, and `conflict_group_id` on `conflict` facts.
- [ ] Rejects any `source_message_id` that does not exist in the matching frozen thread fixture.
- [ ] Drafting helper creates `draft` label files with verbatim quote checks via `verify_evidence_span`.
- [ ] Validator reports counts of `draft` vs `verified` threads and blocks official scoring when unverified files are included without an explicit `--include-drafts` flag.
- [ ] Verified with offline `pytest` tests covering valid and invalid answer keys.
