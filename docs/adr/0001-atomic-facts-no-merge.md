# Keep facts atomic and drop merge in v1

Every **Fact** represents one atomic claim from one **Source** and is never merged with another **Fact** into a combined statement. When a newer **Fact** arrives, the system only assigns a **Judgment** of **kill**, **confirm**, **conflict**, or **unrelated**.

## Considered Options

- **Merge similar claims:** Dropped because combining two claims blurs who said what and when, making attribution, source highlighting, and the 35–40 thread eval ambiguous.
