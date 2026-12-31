"use client";

import { useState } from "react";
import type { Card, Fact, Source } from "@/lib/types";
import { groupConflicts } from "@/lib/fact-actions";
import { ConflictPanel } from "./conflict-panel";
import { DeadFactRow, LiveFactRow } from "./fact-row";
import { LineageView } from "./lineage-view";

interface CardViewProps {
  card: Card;
  facts: Fact[];
  sources: Source[];
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
  onResolveConflict: (winnerId: string, conflictGroupId: string) => void;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
  onUndoFact?: (factId: string) => Promise<void>;
  mode?: "card" | "lineage";
  onModeChange?: (mode: "card" | "lineage") => void;
}

export function CardView({
  card,
  facts,
  sources,
  onOpenSource,
  onOpenTimeline,
  onResolveConflict,
  onKillFact,
  onEditFact,
  onUndoFact,
  mode: controlledMode,
  onModeChange,
}: CardViewProps) {
  const [localMode, setLocalMode] = useState<"card" | "lineage">("card");
  const mode = controlledMode ?? localMode;
  const setMode = onModeChange ?? setLocalMode;

  const sourceMap = new Map(sources.map((s) => [s.id, s]));
  const factMap = new Map(facts.map((f) => [f.id, f]));

  const liveFacts = facts.filter((f) => f.status === "live");
  const conflictGroups = groupConflicts(facts);
  const conflictCount = facts.filter((f) => f.status === "conflict").length;
  const deadFacts = facts.filter((f) => f.status === "dead");

  return (
    <div className="w-full max-w-[720px] mx-auto bg-surface border border-line rounded-[16px] shadow-card px-8 py-7">
      <div className="mb-4">
        <div className="inline-flex items-center p-[3px] rounded-full bg-subtle">
          {(["card", "lineage"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setMode(tab)}
              className={`px-3 py-1 rounded-full text-[13px] font-medium transition-all cursor-pointer ${
                mode === tab
                  ? "bg-surface text-ink shadow-toggle"
                  : "text-ink-muted hover:text-ink-secondary"
              }`}
            >
              {tab}
            </button>
          ))}
        </div>
      </div>

      <div className="pb-5 border-b border-line-subtle">
        <h1 className="text-[24px] font-semibold tracking-[-0.025em] leading-[1.25] text-ink">
          {card.name}
        </h1>
        <p className="mt-1 text-[13px] text-ink-muted">
          {card.subtitle ? `${card.subtitle} · ` : ""}
          {liveFacts.length + conflictCount} live · {deadFacts.length} dead · last updated{" "}
          {card.lastUpdated}
        </p>
      </div>

      {mode === "lineage" ? (
        <LineageView facts={facts} sources={sources} onSelectFact={onOpenSource} />
      ) : (
        <div className="pt-6 space-y-6">
          {liveFacts.length === 0 && conflictCount === 0 && deadFacts.length === 0 ? (
            <div className="py-10 text-center">
              <p className="text-[14.5px] text-ink-secondary">no facts yet.</p>
              <p className="mt-1 text-[13px] text-ink-muted">
                add a thread or note to start building this card.
              </p>
            </div>
          ) : (
            <section>
              <div className="flex items-center gap-2 mb-2">
                <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em]">
                  true now
                </h2>
                <span className="px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11.5px] font-medium text-ink-secondary">
                  {liveFacts.length}
                </span>
              </div>
              <div className="divide-y divide-line-subtle">
                {liveFacts.map((fact) => (
                  <LiveFactRow
                    key={fact.id}
                    fact={fact}
                    source={sourceMap.get(fact.sourceId)}
                    replaced={fact.replacesFactId ? factMap.get(fact.replacesFactId) : undefined}
                    onOpenSource={onOpenSource}
                    onOpenTimeline={onOpenTimeline}
                    onKillFact={onKillFact}
                    onEditFact={onEditFact}
                    onUndoFact={onUndoFact}
                  />
                ))}
              </div>
            </section>
          )}

          <ConflictPanel
            groups={conflictGroups}
            sourceMap={sourceMap}
            onOpenSource={onOpenSource}
            onResolveConflict={onResolveConflict}
            onKillFact={onKillFact}
            onEditFact={onEditFact}
            onUndoFact={onUndoFact}
          />

          {deadFacts.length > 0 && (
            <section>
              <div className="flex items-center gap-2 mb-2">
                <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em]">
                  dead
                </h2>
                <span className="px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11.5px] font-medium text-ink-secondary">
                  {deadFacts.length}
                </span>
              </div>
              <div className="divide-y divide-line-subtle">
                {deadFacts.map((fact) => (
                  <DeadFactRow
                    key={fact.id}
                    fact={fact}
                    source={sourceMap.get(fact.sourceId)}
                    killer={fact.killedByFactId ? factMap.get(fact.killedByFactId) : undefined}
                    onOpenSource={onOpenSource}
                    onOpenTimeline={onOpenTimeline}
                    onUndoFact={onUndoFact}
                  />
                ))}
              </div>
            </section>
          )}

          {card.lastQuote.text && (
            <section className="pt-1">
              <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em] mb-2.5">
                last thing said
              </h2>
              <div className="rounded-[12px] bg-subtle border border-line-subtle px-5 py-4">
                <p className="text-[16px] font-semibold tracking-[-0.01em] leading-[1.4] text-ink">
                  &ldquo;{card.lastQuote.text}&rdquo;
                </p>
                <p className="mt-1.5 text-[13px] text-ink-muted">
                  {card.lastQuote.author} · {card.lastQuote.sourceLabel} ·{" "}
                  {card.lastQuote.dateLabel}
                </p>
              </div>
            </section>
          )}

          <p className="pt-2 text-center text-[12.5px] text-ink-muted">
            every line opens the original message with the highlighted sentence.
          </p>
        </div>
      )}
    </div>
  );
}
