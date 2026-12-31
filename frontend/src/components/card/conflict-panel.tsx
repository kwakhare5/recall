"use client";

import { useState } from "react";
import type { Fact, Source } from "@/lib/types";
import { sourceKindLabel } from "@/components/brand/source-icon";
import { FactEditForm, FactRetractForm } from "./fact-action-forms";

interface ConflictItemActionsProps {
  fact: Fact;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
  onUndoFact?: (factId: string) => Promise<void>;
}

function ConflictFactItem({
  fact,
  source,
  conflictGroupId,
  onOpenSource,
  onResolveConflict,
  onKillFact,
  onEditFact,
  onUndoFact,
}: {
  fact: Fact;
  source?: Source;
  conflictGroupId: string;
  onOpenSource: (fact: Fact) => void;
  onResolveConflict: (winnerId: string, conflictGroupId: string) => void;
} & ConflictItemActionsProps) {
  const [mode, setMode] = useState<"idle" | "edit" | "retract">("idle");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const canUndo = Boolean(onUndoFact) && fact.canUndo === true;

  const submitEdit = async (claim: string, lane?: string) => {
    if (!onEditFact) return;
    setBusy(true);
    setActionError(null);
    try {
      await onEditFact(fact.id, claim, lane);
      setMode("idle");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not edit fact");
    } finally {
      setBusy(false);
    }
  };

  const submitRetract = async (reason: string) => {
    if (!onKillFact) return;
    setBusy(true);
    setActionError(null);
    try {
      await onKillFact(fact.id, reason);
      setMode("idle");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not retract fact");
    } finally {
      setBusy(false);
    }
  };

  const handleUndo = async () => {
    if (!onUndoFact) return;
    setBusy(true);
    setActionError(null);
    try {
      await onUndoFact(fact.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not undo change");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="py-2.5 first:pt-0 last:pb-0">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <button
            type="button"
            onClick={() => onOpenSource(fact)}
            className="text-left text-[14.5px] font-medium text-ink hover:underline cursor-pointer"
          >
            {fact.claim}
          </button>
          <div className="text-[12.5px] text-ink-muted mt-0.5 flex items-center flex-wrap gap-x-2 gap-y-1">
            <span>
              {fact.author} · {source ? sourceKindLabel(source.kind) : "note"} ·{" "}
              {fact.dateLabel}
            </span>
            {mode === "idle" && (onEditFact || onKillFact || canUndo) && (
              <span className="inline-flex items-center gap-2">
                {onEditFact && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setActionError(null);
                      setMode("edit");
                    }}
                    className="text-[12px] text-ink-muted hover:text-ink cursor-pointer"
                  >
                    edit
                  </button>
                )}
                {onKillFact && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setActionError(null);
                      setMode("retract");
                    }}
                    className="text-[12px] text-ink-muted hover:text-ink cursor-pointer"
                  >
                    retract
                  </button>
                )}
                {canUndo && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={handleUndo}
                    className="text-[12px] text-ink-muted hover:text-ink disabled:opacity-60 cursor-pointer"
                  >
                    {busy ? "undoing..." : "undo"}
                  </button>
                )}
              </span>
            )}
          </div>
        </div>
        <button
          type="button"
          onClick={() => onResolveConflict(fact.id, conflictGroupId)}
          className="shrink-0 h-8 px-3 rounded-[8px] bg-surface border border-line text-[12.5px] font-medium text-ink hover:border-ink-muted transition-colors cursor-pointer"
        >
          keep this
        </button>
      </div>

      {mode === "edit" && (
        <FactEditForm
          initialClaim={fact.claim}
          initialLane={fact.lane}
          busy={busy}
          error={actionError}
          onSubmit={submitEdit}
          onCancel={() => {
            setMode("idle");
            setActionError(null);
          }}
        />
      )}

      {mode === "retract" && (
        <FactRetractForm
          busy={busy}
          error={actionError}
          onSubmit={submitRetract}
          onCancel={() => {
            setMode("idle");
            setActionError(null);
          }}
        />
      )}

      {mode === "idle" && actionError && (
        <p className="mt-2 inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
          {actionError}
        </p>
      )}
    </div>
  );
}

interface ConflictPanelProps {
  groups: Array<[string, Fact[]]>;
  sourceMap: Map<string, Source>;
  onOpenSource: (fact: Fact) => void;
  onResolveConflict: (winnerId: string, conflictGroupId: string) => void;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
  onUndoFact?: (factId: string) => Promise<void>;
}

export function ConflictPanel({
  groups,
  sourceMap,
  onOpenSource,
  onResolveConflict,
  onKillFact,
  onEditFact,
  onUndoFact,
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
              {items.map((fact) => (
                <ConflictFactItem
                  key={fact.id}
                  fact={fact}
                  source={sourceMap.get(fact.sourceId)}
                  conflictGroupId={groupId}
                  onOpenSource={onOpenSource}
                  onResolveConflict={onResolveConflict}
                  onKillFact={onKillFact}
                  onEditFact={onEditFact}
                  onUndoFact={onUndoFact}
                />
              ))}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
