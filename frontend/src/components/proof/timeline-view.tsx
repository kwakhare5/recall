"use client";

import { ArrowLeft } from "lucide-react";
import type { Card, Fact, Source } from "@/lib/types";
import { sourceKindLabel } from "@/components/brand/source-icon";

interface TimelineViewProps {
  card: Card;
  focusFact: Fact;
  chain: Fact[];
  sources: Source[];
  onBack: () => void;
  onOpenSource: (fact: Fact) => void;
}

export function TimelineView({
  card,
  focusFact,
  chain,
  sources,
  onBack,
  onOpenSource,
}: TimelineViewProps) {
  const sourceMap = new Map(sources.map((s) => [s.id, s]));
  const liveCount = chain.filter((f) => f.status !== "dead").length;
  const firstDate = chain[0]?.dateLabel ?? focusFact.dateLabel;
  const lastDate = chain[chain.length - 1]?.dateLabel ?? focusFact.dateLabel;

  return (
    <div className="w-full max-w-[720px] mx-auto px-6 pb-20">
      <button
        type="button"
        onClick={onBack}
        className="inline-flex items-center gap-1.5 text-[13px] text-ink-muted hover:text-ink mb-5 cursor-pointer"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        {card.name}
      </button>

      <div className="bg-surface border border-line rounded-[16px] shadow-card px-8 py-7">
        <h1 className="text-[22px] font-semibold tracking-[-0.02em] text-ink">
          {focusFact.claim}
        </h1>
        <p className="mt-1 text-[13px] text-ink-muted">
          {chain.length} {chain.length === 1 ? "entry" : "entries"} · {firstDate} to {lastDate} ·{" "}
          {liveCount} live · lane: {focusFact.lane}
        </p>

        <div className="mt-8 pl-2">
          {chain.map((fact, idx) => {
            const isDead = fact.status === "dead";
            const src = sourceMap.get(fact.sourceId);
            const isLast = idx === chain.length - 1;
            const nextFact = !isLast ? chain[idx + 1] : undefined;
            const isReplacedByNext =
              isDead &&
              nextFact !== undefined &&
              (fact.killedByFactId === nextFact.id || nextFact.replacesFactId === fact.id);

            return (
              <div key={fact.id} className="flex gap-5">
                <div className="w-12 shrink-0 pt-0.5 text-[12.5px] text-ink-muted text-right">
                  {fact.dateLabel}
                </div>

                <div className="relative flex flex-col items-center">
                  <span
                    className={`mt-1.5 w-2.5 h-2.5 rounded-full shrink-0 ${
                      isDead
                        ? "bg-surface border-[1.5px] border-line-inactive"
                        : fact.status === "conflict"
                        ? "bg-amber-line"
                        : "bg-ink"
                    }`}
                  />
                  {!isLast && (
                    <div className="w-[1px] flex-1 min-h-[52px] bg-line-subtle my-1 relative">
                      {isReplacedByNext && (
                        <span className="absolute left-3 top-1/2 -translate-y-1/2 text-[11.5px] text-ink-muted whitespace-nowrap">
                          replaced
                        </span>
                      )}
                    </div>
                  )}
                </div>

                <div className="pb-8 flex-1 min-w-0">
                  <button
                    type="button"
                    onClick={() => onOpenSource(fact)}
                    className="text-left group cursor-pointer"
                  >
                    <div className="flex items-center flex-wrap gap-2">
                      <span
                        className={`text-[15px] leading-[1.4] group-hover:underline ${
                          isDead ? "text-ink-muted line-through" : "text-ink font-medium"
                        }`}
                      >
                        {fact.claim}
                      </span>
                      {fact.status === "live" && (
                        <span className="px-2 py-0.5 rounded-[5px] bg-subtle text-[11.5px] font-medium text-ink-secondary">
                          live
                        </span>
                      )}
                      {fact.status === "conflict" && (
                        <span className="px-2 py-0.5 rounded-[5px] bg-amber-bg text-[11.5px] font-medium text-amber-text">
                          conflict
                        </span>
                      )}
                    </div>
                    <p className="mt-1 text-[13px] text-ink-muted">
                      {src ? sourceKindLabel(src.kind) : "note"} · {fact.author}
                      {isDead && ` · dead ${fact.killedDateLabel ?? fact.dateLabel}`}
                    </p>
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        <p className="pt-4 border-t border-line-subtle text-center text-[12.5px] text-ink-muted">
          one claim chain, oldest first. nothing is ever deleted.
        </p>
      </div>
    </div>
  );
}
