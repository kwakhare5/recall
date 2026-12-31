"use client";

import { useState } from "react";
import type { Fact, Source } from "@/lib/types";
import { SourceIcon, sourceKindLabel } from "@/components/brand/source-icon";

interface LiveFactRowProps {
  fact: Fact;
  source?: Source;
  replaced?: Fact;
  onOpenSource: (fact: Fact) => void;
  onOpenTimeline: (fact: Fact) => void;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
}

export function LiveFactRow({
  fact,
  source,
  replaced,
  onOpenSource,
  onOpenTimeline,
  onKillFact,
  onEditFact,
}: LiveFactRowProps) {
  const [mode, setMode] = useState<"idle" | "edit" | "retract">("idle");
  const [draftClaim, setDraftClaim] = useState(fact.claim);
  const [draftLane, setDraftLane] = useState(fact.lane);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const openEdit = () => {
    setDraftClaim(fact.claim);
    setDraftLane(fact.lane);
    setActionError(null);
    setMode("edit");
  };

  const openRetract = () => {
    setReason("");
    setActionError(null);
    setMode("retract");
  };

  const closeForm = () => {
    setMode("idle");
    setActionError(null);
  };

  const submitEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedClaim = draftClaim.trim();
    if (!trimmedClaim) {
      setActionError("claim cannot be empty");
      return;
    }
    if (!onEditFact) return;
    setBusy(true);
    setActionError(null);
    try {
      await onEditFact(fact.id, trimmedClaim, draftLane.trim() || undefined);
      setMode("idle");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not edit fact");
    } finally {
      setBusy(false);
    }
  };

  const submitRetract = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!onKillFact) return;
    setBusy(true);
    setActionError(null);
    try {
      await onKillFact(fact.id, reason.trim());
      setMode("idle");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not retract fact");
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
          {mode === "idle" && (onEditFact || onKillFact) && (
            <span className="inline-flex items-center gap-2 ml-1 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
              {onEditFact && (
                <button
                  type="button"
                  onClick={openEdit}
                  className="text-[12px] text-ink-muted hover:text-ink cursor-pointer"
                >
                  edit
                </button>
              )}
              {onKillFact && (
                <button
                  type="button"
                  onClick={openRetract}
                  className="text-[12px] text-ink-muted hover:text-ink cursor-pointer"
                >
                  retract
                </button>
              )}
            </span>
          )}
        </div>

        {mode === "edit" && (
          <form onSubmit={submitEdit} className="mt-3 space-y-2">
            <input
              type="text"
              value={draftClaim}
              onChange={(e) => setDraftClaim(e.target.value)}
              maxLength={1000}
              disabled={busy}
              aria-label="updated claim"
              placeholder="updated claim"
              className="w-full px-3 py-1.5 rounded-[8px] bg-surface border border-line text-[13.5px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
            />
            <div className="flex items-center flex-wrap gap-2">
              <input
                type="text"
                value={draftLane}
                onChange={(e) => setDraftLane(e.target.value)}
                maxLength={120}
                disabled={busy}
                aria-label="lane (optional)"
                placeholder="lane (optional)"
                className="w-40 px-3 py-1.5 rounded-[8px] bg-surface border border-line text-[12.5px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
              />
              <button
                type="submit"
                disabled={busy}
                className="h-8 px-3 rounded-[8px] bg-ink text-surface text-[12.5px] font-medium hover:bg-ink-hover disabled:opacity-60 transition-colors cursor-pointer"
              >
                {busy ? "saving..." : "save"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={closeForm}
                className="h-8 px-2.5 rounded-[8px] text-[12.5px] text-ink-muted hover:text-ink cursor-pointer"
              >
                cancel
              </button>
            </div>
            {actionError && (
              <p className="inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
                {actionError}
              </p>
            )}
          </form>
        )}

        {mode === "retract" && (
          <form onSubmit={submitRetract} className="mt-3 space-y-2">
            <div className="flex items-center flex-wrap gap-2">
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={400}
                disabled={busy}
                aria-label="retraction reason (optional)"
                placeholder="reason (optional)"
                className="flex-1 min-w-[180px] px-3 py-1.5 rounded-[8px] bg-surface border border-line text-[13px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
              />
              <button
                type="submit"
                disabled={busy}
                className="h-8 px-3 rounded-[8px] bg-amber-bg border border-amber-line/40 text-amber-text text-[12.5px] font-medium hover:border-amber-line disabled:opacity-60 transition-colors cursor-pointer"
              >
                {busy ? "saving..." : "mark dead"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={closeForm}
                className="h-8 px-2.5 rounded-[8px] text-[12.5px] text-ink-muted hover:text-ink cursor-pointer"
              >
                cancel
              </button>
            </div>
            {actionError && (
              <p className="inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
                {actionError}
              </p>
            )}
          </form>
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
            {fact.resolvedBy === "human" && " · picked by you"}
          </span>
          {fact.resolvedBy !== "human" && onUndoFact && (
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
