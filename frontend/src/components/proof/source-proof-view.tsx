"use client";

import { useState } from "react";
import { ArrowLeft, ArrowLeftRight, ExternalLink, FileText } from "lucide-react";
import type { Card, Fact, Source } from "@/lib/types";
import { sourceKindLabel } from "@/components/brand/source-icon";

interface SourceProofViewProps {
  card: Card;
  fact: Fact;
  source: Source;
  replacedFact?: Fact;
  onBack: () => void;
  onKillFact?: (factId: string, reason?: string) => Promise<void>;
  onEditFact?: (factId: string, claim: string, lane?: string) => Promise<void>;
  onUndoFact?: (factId: string) => Promise<void>;
}

function renderHighlightedBody(
  body: string,
  quote: string,
  verified: boolean,
  start?: number,
  end?: number
) {
  if (!verified) return <span>{body}</span>;

  let sliceStart = -1;
  let sliceEnd = -1;
  if (
    typeof start === "number" &&
    typeof end === "number" &&
    start >= 0 &&
    end >= start &&
    end <= body.length
  ) {
    sliceStart = start;
    sliceEnd = end;
  } else if (quote) {
    const idx = body.indexOf(quote);
    if (idx !== -1) {
      sliceStart = idx;
      sliceEnd = idx + quote.length;
    }
  }

  if (sliceStart === -1 || sliceEnd <= sliceStart) return <span>{body}</span>;

  return (
    <>
      {body.slice(0, sliceStart)}
      <mark className="bg-amber-bg text-ink rounded-[4px] px-1 py-0.5">
        {body.slice(sliceStart, sliceEnd)}
      </mark>
      {body.slice(sliceEnd)}
    </>
  );
}

export function SourceProofView({
  card,
  fact,
  source,
  replacedFact,
  onBack,
  onKillFact,
  onEditFact,
  onUndoFact,
}: SourceProofViewProps) {
  const [mode, setMode] = useState<"idle" | "edit" | "retract">("idle");
  const [draftClaim, setDraftClaim] = useState(fact.claim);
  const [draftLane, setDraftLane] = useState(fact.lane);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const proofBody = fact.messageBody ?? source.body;
  const proofUrl = fact.messageUrl ?? source.url;
  const canEdit = Boolean(onEditFact) && (fact.status === "live" || fact.status === "conflict");
  const canRetract = Boolean(onKillFact) && (fact.status === "live" || fact.status === "conflict");
  const canUndo = Boolean(onUndoFact) && fact.resolvedBy !== "human";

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
    <div className="w-full max-w-[720px] mx-auto px-6 pb-20">
      <button
        type="button"
        onClick={onBack}
        className="inline-flex items-center gap-1.5 text-[13px] text-ink-muted hover:text-ink mb-5 cursor-pointer"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        {card.name}
      </button>

      <div className="bg-surface border border-line rounded-[16px] shadow-card overflow-hidden">
        <div className="px-7 py-6 border-b border-line-subtle">
          <p className="text-[12px] font-medium text-ink-muted">pulled from this source</p>
          <h1 className="mt-1.5 text-[20px] font-semibold tracking-[-0.02em] text-ink leading-[1.3]">
            {fact.claim}
          </h1>

          {replacedFact && (
            <div className="mt-3 flex items-center flex-wrap gap-2 text-[12.5px]">
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text font-medium">
                <ArrowLeftRight className="w-3 h-3" />
                replaces
              </span>
              <span className="text-ink-secondary">
                {replacedFact.claim} · said {replacedFact.dateLabel}
              </span>
            </div>
          )}

          {!fact.evidenceVerified && (
            <p className="mt-3 text-[12.5px] text-amber-text bg-amber-bg inline-block px-2.5 py-1 rounded-[6px]">
              unverified quote. exact match not found in source.
            </p>
          )}

          {fact.status === "dead" && (
            <p className="mt-3 text-[12.5px] text-ink-muted">
              dead {fact.killedDateLabel ?? fact.dateLabel}
              {fact.killedReason ? ` · ${fact.killedReason}` : ""}
            </p>
          )}

          {(canEdit || canRetract || canUndo) && mode === "idle" && (
            <div className="mt-4 flex items-center flex-wrap gap-2">
              {canEdit && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={openEdit}
                  className="h-8 px-3 rounded-[8px] bg-surface border border-line text-[12.5px] font-medium text-ink hover:border-ink-muted disabled:opacity-60 transition-colors cursor-pointer"
                >
                  edit
                </button>
              )}
              {canRetract && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={openRetract}
                  className="h-8 px-3 rounded-[8px] bg-surface border border-line text-[12.5px] font-medium text-ink-secondary hover:text-ink hover:border-ink-muted disabled:opacity-60 transition-colors cursor-pointer"
                >
                  retract
                </button>
              )}
              {canUndo && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleUndo}
                  className="h-8 px-3 rounded-[8px] text-[12.5px] font-medium text-ink-muted hover:text-ink hover:bg-subtle disabled:opacity-60 transition-colors cursor-pointer"
                >
                  {busy ? "undoing..." : "undo"}
                </button>
              )}
            </div>
          )}

          {mode === "edit" && (
            <form onSubmit={submitEdit} className="mt-4 space-y-2.5">
              <input
                type="text"
                value={draftClaim}
                onChange={(e) => setDraftClaim(e.target.value)}
                maxLength={1000}
                disabled={busy}
                aria-label="updated claim"
                placeholder="updated claim"
                className="w-full px-3 py-2 rounded-[8px] bg-surface border border-line text-[14px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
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
                  className="w-44 px-3 py-1.5 rounded-[8px] bg-surface border border-line text-[13px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
                />
                <button
                  type="submit"
                  disabled={busy}
                  className="h-8 px-3.5 rounded-[8px] bg-ink text-surface text-[12.5px] font-medium hover:bg-ink-hover disabled:opacity-60 transition-colors cursor-pointer"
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
            </form>
          )}

          {mode === "retract" && (
            <form onSubmit={submitRetract} className="mt-4 flex items-center flex-wrap gap-2">
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={400}
                disabled={busy}
                aria-label="retraction reason (optional)"
                placeholder="reason (optional)"
                className="flex-1 min-w-[200px] px-3 py-1.5 rounded-[8px] bg-surface border border-line text-[13px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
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
            </form>
          )}

          {actionError && (
            <p className="mt-3 inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12.5px] text-amber-text">
              {actionError}
            </p>
          )}
        </div>

        <div className="px-7 py-3.5 border-b border-line-subtle flex items-center justify-between text-[13px]">
          <div className="flex items-center gap-2">
            <FileText className="w-3.5 h-3.5 text-ink-muted" />
            <span className="font-medium text-ink">{source.title}</span>
            <span className="px-2 py-0.5 rounded-[6px] bg-subtle text-[11.5px] text-ink-secondary">
              {sourceKindLabel(source.kind)}
            </span>
          </div>
          {proofUrl ? (
            <a
              href={proofUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-ink-muted hover:text-ink"
            >
              original
              <ExternalLink className="w-3 h-3" />
            </a>
          ) : (
            <span className="text-ink-muted">original note</span>
          )}
        </div>

        <div className="px-7 py-7">
          {fact.messageAuthor && (
            <p className="mb-2 text-[12.5px] text-ink-muted">
              {fact.messageAuthor}
              {fact.messageDateLabel ? ` · ${fact.messageDateLabel}` : ""}
            </p>
          )}
          <p className="text-[15.5px] leading-[1.7] text-ink whitespace-pre-wrap">
            {renderHighlightedBody(
              proofBody,
              fact.evidenceQuote,
              fact.evidenceVerified,
              fact.evidenceStart,
              fact.evidenceEnd
            )}
          </p>
        </div>

        <p className="px-7 py-4 border-t border-line-subtle text-center text-[12.5px] text-ink-muted">
          the source is kept as written. every fact points back to it.
        </p>
      </div>
    </div>
  );
}
