# Verify evidence spans by offset and resolve conflicts non-destructively

Every **Evidence Span** returned by a model must match its **Source** verbatim so character offsets can be computed server-side; non-matching quotes are flagged `unverified` instead of rendered as guessed highlights. When a human resolves a **Conflict**, the losing **Fact** is marked **Dead** with `killed_by` pointing to the winning **Fact** and `resolved_by = human`, preserving the full history.
