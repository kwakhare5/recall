"use client";

import { useState } from "react";
import type { Fact, Source } from "@/lib/types";
import { SourceIcon, sourceKindLabel } from "@/components/brand/source-icon";
import {
  FactEditForm,
  FactRetractForm,
  formatHumanDeadLabel,
} from "./fact-action-forms";

interface LiveFactRowProps {
  fact: Fact;
  source?: Source;
  replaced?: Fact;
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
  onUndoFact?: (factId: string) => Promise<void>;
}

export function LiveFactRow({
  fact,
  source,
  replaced,
  onOpenSource,
  onOpenTimeline,
  onKillFact,
  onEditFact,
  onUndoFact,
}: LiveFactRowProps) {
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
          {mode === "idle" && (onEditFact || onKillFact || canUndo) && (
            <span className="inline-flex items-center gap-2 ml-1 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-within:opacity-100 transition-opacity">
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
    </div>
  );
}

interface DeadFactRowProps {
  fact: Fact;
  source?: Source;
  killer?: Fact;
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
  onUndoFact?: (factId: string) => Promise<void>;
}

export function DeadFactRow({
  fact,
  source,
  killer,
  onOpenSource,
  onOpenTimeline,
  onUndoFact,
}: DeadFactRowProps) {
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const humanLabel = formatHumanDeadLabel(fact);
  const canUndo = Boolean(onUndoFact) && fact.canUndo === true;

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
    <div className="py-4 flex items-start gap-3.5 group">
      <SourceIcon kind={source?.kind ?? "call_note"} />
      <div className="min-w-0 flex-1">
        <button
          type="button"
          onClick={() => onOpenSource(fact)}
          className="text-left text-[15px] font-normal leading-[1.45] text-ink-muted line-through hover:text-ink-secondary cursor-pointer"
        >
          {fact.claim}
        </button>
        <div className="mt-1 flex items-center flex-wrap gap-x-2 gap-y-1 text-[13px] text-ink-muted">
          <span>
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
            {humanLabel && ` · ${humanLabel}`}
            {!humanLabel && fact.killedReason && ` · ${fact.killedReason}`}
          </span>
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
        </div>
        {actionError && (
          <p className="mt-2 inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
            {actionError}
          </p>
        )}
      </div>
    </div>
  );
}
