"use client";

import type { Fact, Source } from "@/lib/types";
import { sourceKindLabel } from "@/components/brand/source-icon";

interface ConflictPanelProps {
  groups: Array<[string, Fact[]]>;
  sourceMap: Map<string, Source>;
  onOpenSource: (fact: Fact) => void;
  onResolveConflict: (winnerId: string, conflictGroupId: string) => void;
}

export function ConflictPanel({
  groups,
  sourceMap,
  onOpenSource,
  onResolveConflict,
}: ConflictPanelProps) {
  if (groups.length === 0) return null;

  return (
    <section>
      <div className="flex items-center gap-2 mb-3">
        <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em]">
          conflicts
        </h2>
        <span className="px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text text-[11.5px] font-medium">
          needs you · {groups.length}
        </span>
      </div>

      <div className="space-y-3">
        {groups.map(([groupId, items]) => (
          <div
            key={groupId}
            className="rounded-[12px] bg-highlight border border-[#efe2be] border-l-[3px] border-l-amber-line p-4 space-y-3"
          >
            <p className="text-[12.5px] text-amber-text font-medium">
              {items.length === 2
                ? "these two live claims clash. pick the one that holds true:"
                : `these ${items.length} live claims clash. pick the one that holds true:`}
            </p>
            <div className="divide-y divide-[#efe2be]">
              {items.map((fact) => {
                const src = sourceMap.get(fact.sourceId);
                return (
                  <div
                    key={fact.id}
                    className="py-2.5 first:pt-0 last:pb-0 flex items-start justify-between gap-4"
                  >
                    <div className="min-w-0">
                      <button
                        type="button"
                        onClick={() => onOpenSource(fact)}
                        className="text-left text-[14.5px] font-medium text-ink hover:underline cursor-pointer"
                      >
                        {fact.claim}
                      </button>
                      <div className="text-[12.5px] text-ink-muted mt-0.5">
                        {fact.author} · {src ? sourceKindLabel(src.kind) : "note"} ·{" "}
                        {fact.dateLabel}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => onResolveConflict(fact.id, groupId)}
                      className="shrink-0 h-8 px-3 rounded-[8px] bg-surface border border-line text-[12.5px] font-medium text-ink hover:border-ink-muted transition-colors cursor-pointer"
                    >
                      keep this
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
