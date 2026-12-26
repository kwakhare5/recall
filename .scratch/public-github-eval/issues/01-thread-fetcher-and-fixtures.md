# 01: Fetch and freeze public GitHub threads

**What to build:** A CLI tool under `eval/` that takes a list of real public GitHub issue/PR URLs, fetches each thread via Recall's existing GitHub REST fetcher, and saves normalized messages as frozen JSON fixtures under `eval/data/threads/` so every benchmark run is reproducible without re-fetching.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Fetches issues and PRs using the existing GitHub REST fetcher and respects `GITHUB_TOKEN` when set.
- [ ] Writes one JSON fixture per thread containing source metadata (`url`, `title`, `kind`, `repo`) and chronologically ordered messages (`external_message_id`, `author`, `posted_at`, `body`).
- [ ] Skips already-frozen threads unless `--force` is passed.
- [ ] Includes a seed list of 20 real public GitHub issue/PR URLs featuring decision changes or reversals.
- [ ] Verified with offline `pytest` tests covering fixture serialization, chronological ordering, and skip-existing behavior.
