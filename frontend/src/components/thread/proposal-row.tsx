"use client";

import { useState } from "react";
import { AlertTriangle, ArrowLeftRight, Check, Pencil } from "lucide-react";
import type { ProposedFact } from "@/lib/types";

interface ProposalRowProps {
  proposal: ProposedFact;
  onToggleAccept: (id: string) => void;
  onToggleKeepBoth: (id: string) => void;
  onUpdateClaim: (id: string, claim: string) => void;
}

export function ProposalRow({
  proposal: p,
  onToggleAccept,
  onToggleKeepBoth,
  onUpdateClaim,
}: ProposalRowProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(p.claim);

  const isReplacement = p.judgment === "kill" && p.targetClaim && !p.keepBoth;
  const isConflict = p.judgment === "conflict";

  const commitEdit = () => {
    onUpdateClaim(p.id, draft.trim() || p.claim);
    setEditing(false);
  };

  return (
    <div
      className={`px-6 py-4 flex items-start justify-between gap-4 transition-colors ${
        isReplacement || isConflict
          ? "bg-highlight border-l-[3px] border-l-amber-line"
          : "bg-surface"
      } ${!p.accepted ? "opacity-50" : ""}`}
    >
      <div className="min-w-0 flex-1">
        {editing ? (
          <div className="flex items-center gap-2">
            <input
              autoFocus
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && commitEdit()}
              className="flex-1 h-9 px-3 rounded-[8px] border border-line bg-surface text-[14.5px] text-ink focus:outline-none focus:border-ink-muted"
            />
            <button
              type="button"
              onClick={commitEdit}
              className="h-9 px-3 rounded-[8px] bg-ink text-surface text-[12.5px] font-medium cursor-pointer"
            >
              done
            </button>
          </div>
        ) : (
          <p className="text-[15px] font-medium text-ink leading-[1.45]">{p.claim}</p>
        )}

        <div className="mt-1 flex items-center flex-wrap gap-2 text-[13px] text-ink-muted">
          <span>
            from {p.sourceLabel} · {p.dateLabel} · {p.lane}
          </span>
          {!p.evidenceVerified && (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11.5px] font-medium text-ink-secondary">
              unverified
            </span>
          )}
        </div>

        {p.judgment === "kill" && p.targetClaim && (
          <div className="mt-2.5 flex items-center flex-wrap gap-2 text-[12.5px]">
            {p.keepBoth ? (
              <span className="text-ink-secondary">keeping both facts live</span>
            ) : (
              <>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text font-medium">
                  <ArrowLeftRight className="w-3 h-3" />
                  replaces
                </span>
                <span className="text-ink-secondary">
                  {p.targetClaim} · said {p.targetDateLabel}
                </span>
              </>
            )}
            <button
              type="button"
              onClick={() => onToggleKeepBoth(p.id)}
              className="underline decoration-line text-ink-secondary hover:text-ink cursor-pointer"
            >
              {p.keepBoth ? "undo keep both" : "keep both"}
            </button>
          </div>
        )}

        {isConflict && p.targetClaim && (
          <div className="mt-2.5 flex items-center flex-wrap gap-2 text-[12.5px]">
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text font-medium">
              <AlertTriangle className="w-3 h-3" />
              conflict
            </span>
            <span className="text-ink-secondary">
              clashes with: {p.targetClaim} · said {p.targetDateLabel}
            </span>
          </div>
        )}

        {p.reason && p.judgment !== "unrelated" && (
          <p className="mt-1.5 text-[12.5px] text-ink-muted">{p.reason}</p>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        <button
          type="button"
          onClick={() => onToggleAccept(p.id)}
          className={`inline-flex items-center gap-1 h-8 px-3 rounded-[8px] border text-[12.5px] font-medium transition-colors cursor-pointer ${
            p.accepted
              ? "bg-surface border-line text-ink"
              : "bg-subtle border-line-subtle text-ink-muted"
          }`}
        >
          <Check className="w-3.5 h-3.5" />
          {p.accepted ? "accepted" : "accept"}
        </button>
        <button
          type="button"
          onClick={() => {
            setDraft(p.claim);
            setEditing(true);
          }}
          className="inline-flex items-center gap-1 h-8 px-2.5 rounded-[8px] text-[12.5px] text-ink-secondary hover:text-ink hover:bg-subtle transition-colors cursor-pointer"
        >
          <Pencil className="w-3 h-3" />
          fix
        </button>
      </div>
    </div>
  );
}
