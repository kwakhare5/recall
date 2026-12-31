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
  const byId = new Map(facts.map((f) => [f.id, f]));
  const neighbors = new Map<string, Set<string>>();

  const link = (a: string, b: string) => {
    if (!byId.has(a) || !byId.has(b) || a === b) return;
    if (!neighbors.has(a)) neighbors.set(a, new Set());
    if (!neighbors.has(b)) neighbors.set(b, new Set());
    neighbors.get(a)!.add(b);
    neighbors.get(b)!.add(a);
  };

  for (const fact of facts) {
    if (fact.replacesFactId) link(fact.id, fact.replacesFactId);
    if (fact.killedByFactId) link(fact.id, fact.killedByFactId);
  }

  const visited = new Set<string>([focusFact.id]);
  const queue: string[] = [focusFact.id];
  while (queue.length > 0) {
    const current = queue.shift()!;
    for (const next of neighbors.get(current) ?? []) {
      if (!visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }

  return Array.from(visited)
    .map((id) => byId.get(id)!)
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
