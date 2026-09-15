# Recall

A decision memory layer that tracks which claims are still true for a project, which ones were replaced, and which ones conflict—with proof linking back to the original message.

## Language

**Card**:
The top-level view for one project or topic, grouping all **Facts** pulled from its **Sources**.
_Avoid_: Account, workspace, board, dashboard

**Source**:
One piece of raw input (a pasted note, email, or GitHub issue/PR thread) preserved verbatim so any **Fact** can point back to the exact sentence it came from.
_Avoid_: Document, attachment, record

**Fact**:
One atomic claim made by a person at a point in time, linked to its **Source** and assigned to a **Lane**.
_Avoid_: Note, bullet, insight, memory item

**Lane**:
A short lowercase topic label (such as `auth` or `deploy`) that groups related **Facts** inside a **Card** and forms one row in the lineage view.
_Avoid_: Tag, category, folder, swimlane

**Judgment**:
The decision made when a new **Fact** is compared against existing **Facts** in the same **Card**: **kill**, **confirm**, **conflict**, or **unrelated**.
_Avoid_: Merge, reconciliation, dedup

**Live**:
A **Fact** that still holds true and has not been replaced.
_Avoid_: Active, open, current

**Dead**:
A **Fact** that was replaced by a newer **Fact**; kept forever with the date it died and the **Fact** that killed it.
_Avoid_: Deleted, archived, stale, closed

**Conflict**:
Two **Live** **Facts** that contradict each other with no clear winner; both stay visible until a human chooses one.
_Avoid_: Discrepancy, mismatch, warning

**Evidence Span**:
The exact sentence or quote inside a **Source** that supports a **Fact**.
_Avoid_: Citation, snippet, excerpt
