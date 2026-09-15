"use client";

import type { Fact, Source } from "@/lib/types";
import { SourceIcon, sourceKindLabel } from "@/components/brand/source-icon";

interface LiveFactRowProps {
  fact: Fact;
  source?: Source;
  replaced?: Fact;
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
}

export function LiveFactRow({
  fact,
  source,
  replaced,
  onOpenSource,
  onOpenTimeline,
}: LiveFactRowProps) {
  return (
    <div className="py-4 flex items-start gap-3.5 group">
      <SourceIcon kind={source?.kind ?? "call_note"} />
      <div className="min-w-0 flex-1">
        <button
          type="button"
          onClick={() => onOpenSource(fact)}
          className="text-left text-[15px] font-medium leading-[1.45] tracking-[-0.01em] text-ink hover:underline cursor-pointer"
        >
          {fact.claim}
          {replaced && (
            <span className="font-normal text-ink-secondary">
              , instead of &ldquo;{replaced.claim}&rdquo;
            </span>
          )}
        </button>
        <div className="mt-1 flex items-center flex-wrap gap-x-2 gap-y-1 text-[13px] text-ink-muted">
          <span>
            {fact.author} · {source ? sourceKindLabel(source.kind) : "note"} ·{" "}
            <button
              type="button"
              onClick={() => onOpenSource(fact)}
              className="underline decoration-line hover:text-ink cursor-pointer"
            >
              {fact.dateLabel}
            </button>
          </span>
          {replaced && (
            <button
              type="button"
              onClick={() => onOpenTimeline(fact)}
              className="px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11.5px] text-ink-secondary hover:text-ink cursor-pointer"
            >
              history
            </button>
          )}
          <span className="text-[12px] text-ink-muted">· {fact.lane}</span>
        </div>
      </div>
    </div>
  );
}

interface DeadFactRowProps {
  fact: Fact;
  source?: Source;
  killer?: Fact;
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
}

export function DeadFactRow({
  fact,
  source,
  killer,
  onOpenSource,
  onOpenTimeline,
}: DeadFactRowProps) {
  return (
    <div className="py-4 flex items-start gap-3.5">
      <SourceIcon kind={source?.kind ?? "call_note"} />
      <div className="min-w-0 flex-1">
        <button
          type="button"
          onClick={() => onOpenSource(fact)}
          className="text-left text-[15px] font-normal leading-[1.45] text-ink-muted line-through hover:text-ink-secondary cursor-pointer"
        >
          {fact.claim}
        </button>
        <div className="mt-1 text-[13px] text-ink-muted">
          dead {fact.killedDateLabel ?? fact.dateLabel}
          {killer && (
            <>
              {" "}
              · killed by{" "}
              <button
                type="button"
                onClick={() => onOpenTimeline(killer)}
                className="text-ink-secondary hover:underline cursor-pointer"
              >
                {killer.claim}
              </button>
            </>
          )}
          {fact.resolvedBy === "human" && " · picked by you"}
        </div>
      </div>
    </div>
  );
}
