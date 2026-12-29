# Eval Summary

## Judgment (end-to-end and conditioned on matched claims)

| Setup | Scored | Failed | Live kept (of gold) | Live kept (of matched) | Live flagged conflict | Wrongly killed | Dead caught | Conflicts caught | False conflicts |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | 34 | 0 | 36/371 (10%) | 36/37 (97%) | 0/37 | 1/371 (0%) | 0/11 (0%) | 0/1 (0%) | 0/37 (0%) |
| recall | 34 | 0 | 209/371 (56%) | 209/239 (87%) | 21/239 | 9/371 (2%) | 3/11 (27%) | 0/1 (0%) | 21/246 (9%) |

## Extraction, Evidence & Efficiency

| Setup | Matched | Missed | Extra facts | Unverified evidence | Evidence failures (empty / wrong msg / altered) | Avg latency (s) | Tokens (in / out) |
|---|---:|---:|---:|---:|---|---:|---:|
| cheap | 38/386 (10%) | 348 | 17 | 21/55 (38%) | 1 / 0 / 20 | 3.62 | 210319 / 7781 |
| recall | 249/386 (65%) | 137 | 207 | 27/456 (6%) | 0 / 1 / 26 | 75.80 | 0 / 0 |

## Notes

- Re-scored offline from `eval/results/baseline-36-gemini-3.5-flash-lite/` (historical snapshot untouched) using the current `app.extract.verify.verify_evidence_span` (exact verbatim + whitespace-only offset recovery) on both `cheap` and `recall`.
- Removed 4 automated docs-preview bot URL facts (`gold-7`, `gold-8`, `gold-9`, `gold-11`) from `fastapi__fastapi__pr-12529.json` (`386` gold facts across the `34` shared threads; `419` across all `36`).
- Apples-to-apples table covers the `34` threads where both setups succeeded; `recall` failed JSON parsing on `2` threads (`astral-sh__uv__issue-7186`, `vercel__next.js__issue-96259`, excluded by `only_slugs`). Across all `36` threads, `cheap` kept `38/401 (9%)` live facts, `1/401 (0%)` wrong kills, and `22/57 (39%)` unverified quotes (`empty=1, wrong_message=0, altered=21`).
- `conflict` predictions are never counted in `live kept`; `recall` flagged `21/239` matched live facts as `conflict`.
- `recall` token usage was not logged in this pre-hardening snapshot (`0 / 0`).
- Semantic claim matching used `embed_cache.json` (read-only, min similarity `0.78`): `0` cache misses across all sets.
