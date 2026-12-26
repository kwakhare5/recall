# 06: Expand to 100 threads and final 3-way benchmark

**What to build:** After the 20-thread pilot gate is approved and a frontier model key is configured, expand the frozen dataset and verified answer keys from 20 to 100 public GitHub threads and run the final 3-way benchmark (cheap baseline vs. frontier baseline vs. Recall) to produce proof numbers for Phase 5.

**Blocked by:** 05 (Run 20-thread pilot and review gate)

**Status:** ready-for-agent

- [ ] Explicit user approval obtained before running any paid bulk API calls or adding a frontier model key.
- [ ] 100 frozen threads exist under `eval/data/threads/` with 100 `verified` answer keys under `eval/data/labels/`.
- [ ] Final 3-way comparison completes and writes `eval/results/full-100/summary.md` and `failures.md`.
- [ ] Real metrics (**Live facts kept**, **Live facts wrongly killed**, **Conflicts caught**, cost/latency) are ready for Phase 5 to publish on `/`.
