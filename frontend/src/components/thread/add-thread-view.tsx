"use client";

import { useState } from "react";
import { ArrowLeft, FileText } from "lucide-react";
import type { Card, Fact, ProposedFact } from "@/lib/types";
import { extractMockProposals, SAMPLE_PASTE_TEXT } from "@/lib/mock-extract";
import { ProposalRow } from "./proposal-row";

interface AddThreadViewProps {
  cards: Card[];
  activeCardId: string;
  existingFacts: Fact[];
  onBack: () => void;
  onSaveProposals: (
    cardId: string,
    rawText: string,
    githubUrl: string,
    proposals: ProposedFact[]
  ) => void;
}

export function AddThreadView({
  cards,
  activeCardId,
  existingFacts,
  onBack,
  onSaveProposals,
}: AddThreadViewProps) {
  const [selectedCardId, setSelectedCardId] = useState(activeCardId);
  const [rawText, setRawText] = useState(SAMPLE_PASTE_TEXT);
  const [githubUrl, setGithubUrl] = useState("");
  const [proposals, setProposals] = useState<ProposedFact[] | null>(() =>
    extractMockProposals(SAMPLE_PASTE_TEXT, activeCardId, existingFacts)
  );

  const handleExtract = () => {
    if (!rawText.trim() && !githubUrl.trim()) return;
    const text = rawText.trim() || `Imported thread from ${githubUrl.trim()}.`;
    setProposals(extractMockProposals(text, selectedCardId, existingFacts));
  };

  const updateProposal = (id: string, patch: Partial<ProposedFact>) => {
    setProposals((prev) =>
      prev ? prev.map((p) => (p.id === id ? { ...p, ...patch } : p)) : prev
    );
  };

  const acceptedCount = proposals?.filter((p) => p.accepted).length ?? 0;

  return (
    <div className="w-full max-w-[720px] mx-auto px-6 pb-20">
      <div className="flex items-center justify-between mb-6">
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center gap-1.5 text-[13px] text-ink-muted hover:text-ink cursor-pointer"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          back
        </button>

        <label className="inline-flex items-center gap-2 text-[13px] text-ink-muted bg-surface border border-line rounded-[10px] px-3 py-1.5">
          <span>adding to</span>
          <select
            value={selectedCardId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSelectedCardId(nextId);
              if (proposals) {
                setProposals(extractMockProposals(rawText, nextId, existingFacts));
              }
            }}
            className="text-ink font-medium bg-transparent focus:outline-none cursor-pointer"
          >
            {cards.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
      </div>

      <h1 className="text-[24px] font-semibold tracking-[-0.025em] text-ink">
        add a thread
      </h1>
      <p className="mt-1.5 text-[14.5px] text-ink-secondary">
        paste a note or a GitHub issue/PR URL. facts get pulled out, and you check them before they land on the card.
      </p>

      <div className="mt-6 bg-surface border border-line rounded-[16px] shadow-card overflow-hidden">
        <div className="px-5 py-3 border-b border-line-subtle flex items-center justify-between text-[13px]">
          <div className="flex items-center gap-2 text-ink font-medium">
            <FileText className="w-3.5 h-3.5 text-ink-muted" />
            <span>raw source</span>
            <span className="px-2 py-0.5 rounded-[6px] bg-subtle text-[11.5px] text-ink-secondary font-medium">
              {githubUrl.trim() ? "GitHub URL" : "pasted note"}
            </span>
          </div>
          <button
            type="button"
            onClick={handleExtract}
            className="text-[12.5px] font-medium text-ink underline decoration-line hover:decoration-ink cursor-pointer"
          >
            re-extract
          </button>
        </div>
        <div className="p-5 space-y-3">
          <input
            type="url"
            value={githubUrl}
            onChange={(e) => setGithubUrl(e.target.value)}
            placeholder="optional: https://github.com/org/repo/issues/123"
            className="w-full h-10 px-3.5 rounded-[10px] bg-subtle border border-line-subtle text-[13.5px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-line"
          />
          <textarea
            rows={4}
            value={rawText}
            onChange={(e) => setRawText(e.target.value)}
            placeholder="paste meeting notes, Slack messages, or an email thread..."
            className="w-full text-[15px] leading-[1.65] text-ink placeholder:text-ink-muted focus:outline-none resize-none bg-transparent"
          />
        </div>
      </div>

      {proposals && (
        <div className="mt-5 bg-surface border border-line rounded-[16px] shadow-card overflow-hidden">
          <div className="px-6 py-4 border-b border-line-subtle flex items-center justify-between gap-4">
            <div className="flex items-center gap-2.5 text-[14px]">
              <span className="font-semibold text-ink">{proposals.length} facts found</span>
              <span className="text-ink-muted">
                {acceptedCount} of {proposals.length} selected
              </span>
            </div>
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() =>
                  setProposals((prev) =>
                    prev ? prev.map((p) => ({ ...p, accepted: true })) : prev
                  )
                }
                className="text-[13px] font-medium text-ink-secondary hover:text-ink cursor-pointer"
              >
                accept all
              </button>
              <button
                type="button"
                disabled={acceptedCount === 0}
                onClick={() => onSaveProposals(selectedCardId, rawText, githubUrl, proposals)}
                className="h-9 px-4 rounded-full bg-ink text-surface text-[13px] font-medium hover:bg-[#2a2a26] disabled:opacity-40 transition-colors cursor-pointer"
              >
                + save {acceptedCount} {acceptedCount === 1 ? "fact" : "facts"}
              </button>
            </div>
          </div>

          <div className="divide-y divide-line-subtle">
            {proposals.map((p) => (
              <ProposalRow
                key={p.id}
                proposal={p}
                onToggleAccept={(id) => {
                  const current = proposals.find((item) => item.id === id);
                  if (current) updateProposal(id, { accepted: !current.accepted });
                }}
                onToggleKeepBoth={(id) => {
                  const current = proposals.find((item) => item.id === id);
                  if (current) updateProposal(id, { keepBoth: !current.keepBoth });
                }}
                onUpdateClaim={(id, claim) => updateProposal(id, { claim })}
              />
            ))}
          </div>

          <p className="px-6 py-3.5 border-t border-line-subtle text-center text-[12.5px] text-ink-muted">
            nothing lands on the card until you save. every fact keeps the source it came from.
          </p>
        </div>
      )}
    </div>
  );
}
