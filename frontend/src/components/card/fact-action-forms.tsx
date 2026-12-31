"use client";

import { useState } from "react";
import type { Fact } from "@/lib/types";

export function formatHumanDeadLabel(fact: Fact): string | null {
  if (fact.resolvedBy !== "human") return null;
  if (fact.killedReason === "resolved by human") return "picked by you";
  if (fact.killedReason === "edited by human") return "edited by you";
  if (fact.killedReason === "undone by human") return "undone by you";
  if (fact.killedReason && fact.killedReason !== "retracted by human") {
    return `retracted by you · ${fact.killedReason}`;
  }
  return "retracted by you";
}

interface FactEditFormProps {
  initialClaim: string;
  initialLane: string;
  busy: boolean;
  error: string | null;
  onSubmit: (claim: string, lane?: string) => Promise<void>;
  onCancel: () => void;
}

export function FactEditForm({
  initialClaim,
  initialLane,
  busy,
  error,
  onSubmit,
  onCancel,
}: FactEditFormProps) {
  const [draftClaim, setDraftClaim] = useState(initialClaim);
  const [draftLane, setDraftLane] = useState(initialLane);
  const [localError, setLocalError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedClaim = draftClaim.trim();
    if (!trimmedClaim) {
      setLocalError("claim cannot be empty");
      return;
    }
    setLocalError(null);
    await onSubmit(trimmedClaim, draftLane.trim() || undefined);
  };

  const shownError = localError ?? error;

  return (
    <form onSubmit={handleSubmit} className="mt-3 space-y-2">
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
          onClick={onCancel}
          className="h-8 px-2.5 rounded-[8px] text-[12.5px] text-ink-muted hover:text-ink cursor-pointer"
        >
          cancel
        </button>
      </div>
      {shownError && (
        <p className="inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
          {shownError}
        </p>
      )}
    </form>
  );
}

interface FactRetractFormProps {
  busy: boolean;
  error: string | null;
  onSubmit: (reason: string) => Promise<void>;
  onCancel: () => void;
}

export function FactRetractForm({
  busy,
  error,
  onSubmit,
  onCancel,
}: FactRetractFormProps) {
  const [reason, setReason] = useState("");

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await onSubmit(reason.trim());
  };

  return (
    <form onSubmit={handleSubmit} className="mt-3 space-y-2">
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
          onClick={onCancel}
          className="h-8 px-2.5 rounded-[8px] text-[12.5px] text-ink-muted hover:text-ink cursor-pointer"
        >
          cancel
        </button>
      </div>
      {error && (
        <p className="inline-block px-2.5 py-1 rounded-[6px] bg-amber-bg text-[12px] text-amber-text">
          {error}
        </p>
      )}
    </form>
  );
}
