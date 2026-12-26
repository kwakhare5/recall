import type { Fact } from "./types";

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
