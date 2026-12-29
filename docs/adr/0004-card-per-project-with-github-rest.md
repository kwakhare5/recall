# Group Sources under a project Card using GitHub REST API

One **Card** represents a project, repo, or topic fed by multiple **Sources**, rather than one **Card** per thread. GitHub issue and PR threads are fetched directly through the GitHub REST API (with an optional `GITHUB_TOKEN`), storing `source_url` and message IDs so re-imports only process new comments.

## Considered Options

- **One Card per thread:** Better suited for the isolated 35–40 thread eval harness, not for ongoing project visibility or the lineage view.
- **Shell out to local `gh` CLI:** Rejected because it breaks in deployed server environments without a logged-in CLI session.
