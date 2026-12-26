# 05: Run 20-thread pilot and review gate

**What to build:** Run the full pilot pipeline across the 20 human-verified threads (Recall vs. cheap baseline, plus frontier baseline if a key is configured), generate the first honest comparison table and failure log, and **stop** for user review before scaling or tuning prompts.

**Blocked by:** 04 (Scorer and failure report)

**Status:** ready-for-agent

- [ ] All 20 pilot answer keys are marked `verified` by the user before scoring.
- [ ] End-to-end pilot run completes and writes `eval/results/pilot-20/summary.md` and `failures.md`.
- [ ] Every wrong kill and missed conflict is summarized plainly so the user can decide whether to tune Recall prompts or proceed to 100 threads.
- [ ] No changes to production code or 100-thread bulk runs happen until the user gives explicit approval.
