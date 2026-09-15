import type { Card, Fact, ProposedFact, Source } from "./types";

export function resolveConflictFacts(
  facts: Fact[],
  winnerId: string,
  conflictGroupId: string
): Fact[] {
  return facts.map((fact) => {
    if (fact.conflictGroupId !== conflictGroupId) return fact;
    if (fact.id === winnerId) {
      return {
        ...fact,
        status: "live",
        conflictGroupId: undefined,
        resolvedBy: "human",
      };
    }
    return {
      ...fact,
      status: "dead",
      conflictGroupId: undefined,
      killedByFactId: winnerId,
      killedDateLabel: "today",
      resolvedBy: "human",
    };
  });
}

export function getClaimChain(facts: Fact[], focusFact: Fact): Fact[] {
  return facts
    .filter((f) => f.cardId === focusFact.cardId && f.lane === focusFact.lane)
    .sort((a, b) => new Date(a.date).getTime() - new Date(b.date).getTime());
}

export function groupConflicts(facts: Fact[]): Array<[string, Fact[]]> {
  const map = new Map<string, Fact[]>();
  for (const fact of facts) {
    if (fact.status !== "conflict") continue;
    const gid = fact.conflictGroupId ?? fact.lane;
    const list = map.get(gid) ?? [];
    list.push(fact);
    map.set(gid, list);
  }
  return Array.from(map.entries());
}

export function applyAcceptedProposals(params: {
  cards: Card[];
  sources: Source[];
  facts: Fact[];
  cardId: string;
  rawText: string;
  githubUrl: string;
  proposals: ProposedFact[];
}): { cards: Card[]; sources: Source[]; facts: Fact[] } | null {
  const { cards, sources, facts, cardId, rawText, githubUrl, proposals } = params;
  const accepted = proposals.filter((p) => p.accepted);
  if (accepted.length === 0) return null;

  const trimmedUrl = githubUrl.trim();
  const trimmedText = rawText.trim();
  const newSourceId = `src-${Date.now()}`;

  const newSource: Source = {
    id: newSourceId,
    cardId,
    kind: trimmedUrl ? "github_issue" : "call_note",
    title: trimmedUrl ? "imported GitHub thread" : "pasted note",
    author: "you",
    date: "2026-12-24",
    dateLabel: "24 dec",
    url: trimmedUrl || undefined,
    body: trimmedText || `Imported from ${trimmedUrl}`,
  };

  const killedIds = new Map<string, string>();
  const newFacts: Fact[] = accepted.map((p, idx) => {
    const id = `fact-${Date.now()}-${idx}`;
    const replaces = p.judgment === "kill" && !p.keepBoth ? p.targetFactId : undefined;
    if (replaces) killedIds.set(replaces, id);

    return {
      id,
      cardId,
      sourceId: newSourceId,
      claim: p.claim,
      lane: p.lane,
      author: p.author,
      date: "2026-12-24",
      dateLabel: p.dateLabel,
      status: "live",
      evidenceQuote: p.evidenceQuote,
      evidenceVerified: newSource.body.toLowerCase().includes(p.evidenceQuote.toLowerCase()),
      replacesFactId: replaces,
    };
  });

  const nextFacts: Fact[] = [
    ...facts.map((f) => {
      const killerId = killedIds.get(f.id);
      if (!killerId) return f;
      return {
        ...f,
        status: "dead" as const,
        killedByFactId: killerId,
        killedDateLabel: "24 dec",
        resolvedBy: "ai" as const,
      };
    }),
    ...newFacts,
  ];

  const nextCards = cards.map((c) =>
    c.id === cardId
      ? {
          ...c,
          lastUpdated: "24 dec",
          summary: newFacts[0]?.claim ?? c.summary,
        }
      : c
  );

  return {
    cards: nextCards,
    sources: [newSource, ...sources],
    facts: nextFacts,
  };
}
