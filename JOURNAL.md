# JOURNAL.md — Work & Evidence Log

Chronological record of meaningful engineering changes and verification evidence. Record facts, not marketing copy.

- **Default (`AGENTS.md`):** Append a compact **4-line card** (`Problem`, `Change`, `Proof`, date heading) after meaningful changes.
- **When using `build-in-public` (`library/seo-and-marketing/build-in-public`):** Use the extended work-card fields (`Still broken / unproven`, `Metric context`, `Engineering references`) when capturing rich proof for public updates.

---

## 2026-12-25 — Phase 1 frontend, landing page, and domain docs
- **Problem:** Recall started with a B2B distributor PRD, scattered screenshots, and a static HTML landing page using `Inter Tight`.
- **Change:** Pivoted to startup/engineering decision memory, wrote `GLOSSARY.md`, `DESIGN.md` (`Figtree`, lowercase UI labels with original capitalization for proper nouns), and ADRs `0001`–`0005`. Scaffolded Next.js `frontend/` with `/` landing page and `/app` interactive UI (mock data), and removed old screenshots and `recall-site/`.
- **Proof:** `cd frontend; npm run build` exited 0 (`/` and `/app` statically prerendered, TypeScript clean). Lint and visual browser check not run.
