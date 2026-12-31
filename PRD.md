# recall, PRD

## 0. The idea

A memory layer for teams and AI agents. Conversations move fast and agents forget. So people and agents keep asking the same questions, or worse, act on a decision that already changed.

Recall fixes that. It reads messy threads, pulls out clear claims (facts), and keeps track of what is still true right now vs what got replaced.

In short, it:

- Takes in raw text: GitHub threads, PR discussions, Slack messages, call notes, docs.
- Pulls out single facts: one claim each, with who said it, when, and a link to the exact message.
- Judges every new fact against the old ones: did it replace an old fact, confirm it, or conflict with it.
- Answers one question: what is true about this topic right now.
- Shows the original message behind every fact in one click.
- Never deletes old facts. Dead facts stay, with the date they died and what killed them.
- Tests itself honestly: how many live facts survived, and how many live facts got wrongly killed.

## 1. What it is

A decision memory tool for small startups and engineering teams. It shows what is true about a project, spec, or issue right now, and what old decisions were replaced—with proof.

## 2. Who it is for

A small startup team (founders, engineers, and their AI coding agents) juggling messy threads across GitHub issues, PRs, Slack, and meeting notes.

Not big companies with full-time project managers rewriting docs every day. Small teams move fast, decisions change in comments, and nobody updates the original doc.

## 3. When someone uses it

- Before starting work on a feature or PR (to avoid building the old spec).
- When a new teammate or AI agent joins a thread and asks "what did we decide?"
- When a founder checks what changed since last week.

## 4. The three questions

- What did we decide now.
- What changed since last time.
- What is still conflicting or unclear.

## 5. What a fact is

One clear claim, true at a point in time, with a source, that can become outdated.

Each fact holds:

- the claim (short and specific)
- who said it
- when they said it
- where it came from (exact message link or quote)
- its status: **live**, **dead**, or **conflict**
- if dead: the date it died and which newer fact killed it

Opinions, jokes, "+1" replies, and vague chatter are noise, not facts.

Old facts are never deleted. Dead ones stay marked dead so you can always see _why_ something changed.

A replaced fact reads as one clear line:

> "Use Postgres instead of SQLite (changed on 14 Jan by @maya)"

Example (real-style GitHub issue thread):

- **Live:** "Auth uses session cookies, not JWTs" — @maya, PR #42 comment, 14 Jan _(replaced: "Use JWTs for auth", 3 Jan)_
- **Live:** "Rate limit is 60 requests/min per key" — @dev, issue #88, 12 Jan
- **Conflict (show both):** "Deploy on Friday" (@sam, 10 Jan) vs "Freeze deploys until Monday" (@maya, 13 Jan)
- **Dead:** "Use JWTs for auth" — killed on 14 Jan by @maya's PR #42 comment

## 6. How facts get in

No forms. No manual "add decision" boxes.

You paste a thread, forward notes, or pass a GitHub issue/PR URL. Recall pulls out the facts automatically and shows them with their source links. If one is wrong, you fix it in one click.

## 7. How a fact dies (the hard part)

Anyone can pull bullet points out of text. That part is easy.

The real product is this single judgment when a new fact arrives:

- **Kill (replace):** The new fact clearly replaces an old one.
- **Confirm:** The new fact agrees with an old one. Keep it live.
- **Conflict:** Two facts clash and the AI cannot tell which one wins. Show both. Never guess.
- **Unrelated:** The new fact is about something else. Keep both live.

Rules:

- Never guess on a close call. If unsure, mark it **conflict** and show both.
- Every dead fact must name the exact newer fact that killed it.
- Keep facts atomic (one claim per fact). Do not squash two separate claims into one.
- Nothing is auto-deleted.

Note on v1: We skipped "merge" on purpose. Merging two lines together blurs who said what and when. Keeping facts separate makes the system easier to trust, test, and explain.

## 8. What the user sees

One search box, one card.

- **True now:** Live facts, noting when a line replaced an older one.
- **Conflicts:** Claims that clash and need a human decision.
- **Dead:** Replaced facts, with the date and what killed them.
- **Last thing said:** The newest thing said, who said it, and when.

Every line opens the exact source message in one click.
No dashboard, no tabs, no task board, no wall of summary text you cannot verify.

## 9. What it refuses to do

- No task lists, reminders, or project boards.
- No auto-editing docs or closing GitHub issues.
- No long AI paragraphs that hide where a claim came from.

## 10. Proof (the eval)

We use **real public data**: 35–40 long GitHub Issues, PR discussions, or RFCs (from repos like FastAPI, Next.js, LangChain, or Python PEPs) where decisions actually changed over time.

We review the answer key for each thread: at the end of the thread, which facts are **live**, which are **dead**, and which **conflict**.

We measure two main numbers:

- **Live facts kept** (did it keep what is still true?)
- **Live facts wrongly killed** (headline metric — killing a live fact causes real mistakes)

We also compare **three setups** on the same 35–40 threads:

1. Cheap model, simple prompt (baseline)
2. Frontier model, simple prompt (ceiling reference)
3. Recall (cheap model + strict rules + "show both if unsure", optionally escalating hard calls to a frontier model)

Goal: Show Recall gets near-frontier safety (very low wrong kills) at a fraction of the cost and speed.

## 11. v1 scope

In:

- Paste text or pass a GitHub issue/PR URL
- Fact extraction with source links
- Kill / Confirm / Conflict judgment
- One clean card (search + topic view)
- 35–40 thread public eval + model comparison table
- Simple read-only API endpoint so AI agents can ask "what is true about X now?"

Out:

- Live Slack or email sync
- Auto-writing back to GitHub/Notion
- User accounts / teams / permissions
- Mobile app
- Voice

## 12. Stack

- **Backend:** FastAPI (Python)
- **Database:** Postgres on Neon (free tier) with `pgvector` for finding related old facts
- **Models:** Fast/cheap model (Groq / Gemini via `EXTRACTION_MODEL`) as default, frontier model for benchmark comparison and optional hard-case escalation
- **Frontend:** One clean Next.js page
- **Eval data:** Public GitHub API (`gh`) pulled into a local test set

## 13. What could break it

- **Wrong kills:** If Recall kills a live decision twice in a week, nobody trusts it.
- **Bad test data:** If the answer key is sloppy or synthetic, the benchmark means nothing.
- **Over-trusting extraction:** If users stop clicking source links, small extraction mistakes pile up silently.

## 14. Build phases

1. **Phase 1 — Frontend & docs *(done)*:** Landing page (`/`), interactive `/app` UI, `GLOSSARY.md`, `DESIGN.md`, and ADRs.
2. **Phase 2 — Backend core *(done)*:** FastAPI service (`backend/`), Neon Postgres + `pgvector` schema, idempotent GitHub REST fetcher, and Groq / Gemini extraction with verbatim **Evidence Span** verification.
3. **Phase 3 — Judgment & wiring *(done)*:** Kill / Confirm / Conflict judgment and `/app` wired to the real backend API.
4. **Phase 4 — Public GitHub eval *(in progress — Gemini-quota runs left)*:** `v1` `46` verified threads + `v2` `24` draft threads (`531/531` verbatim-verified facts) and `7` multi-thread **Card** cases (`11` verified `cross_thread_links`); Ticket `08` (`train` ablations) and Ticket `13` (`held_out` + frontier ceiling) wait on Gemini quota reset.
5. **Phase 5 — Agent API & hardening *(done)*:** Read-only `GET /cards/{id}/live`, stdio MCP, and Waves 1–4 shipped (Next.js `/api/recall` proxy, `RECALL_API_KEY` + `AUTH_REQUIRED_FOR_READS=true`, rate limiting, HMAC `proposalToken`, `GET /search`, manual kill/edit/undo, SSE ingest stream, `Server-Timing` + `ingest_runs` ledger, Playwright E2E, `177/177` backend tests). Publish final eval numbers on `/` after Ticket `13`.
