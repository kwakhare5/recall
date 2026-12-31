"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowLeft, FileText } from "lucide-react";
import type { Card, ProposedFact } from "@/lib/types";
import { ingestSourceStream, type IngestStage } from "@/lib/ingest-stream";
import { ProposalRow } from "./proposal-row";

const STAGE_ORDER: IngestStage[] = [
  "fetching",
  "extracting",
  "embedding",
  "judging",
];

const STAGE_LABELS: Record<IngestStage, string> = {
  fetching: "fetching thread...",
  extracting: "pulling out facts...",
  embedding: "matching similar facts...",
  judging: "checking for changes...",
};

interface AddThreadViewProps {
  cards: Card[];
  activeCardId: string;
  onBack: () => void;
  onSaveProposals: (cardId: string, proposals: ProposedFact[]) => Promise<void>;
}

interface PendingIngest {
  cardId: string;
  githubUrl?: string;
  rawText?: string;
}

function toUiErrorMessage(err: unknown, fallback: string): string {
  const raw = err instanceof Error ? err.message.trim() : "";
  if (!raw) return fallback;
  if (raw.toLowerCase() === "failed to fetch") {
    return "could not reach the API. try again.";
  }
  return raw;
}

export function AddThreadView({
  cards,
  activeCardId,
  onBack,
  onSaveProposals,
}: AddThreadViewProps) {
  const [selectedCardId, setSelectedCardId] = useState(activeCardId);
  const [rawText, setRawText] = useState("");
  const [githubUrl, setGithubUrl] = useState("");
  const [extracting, setExtracting] = useState(false);
  const [activeStage, setActiveStage] = useState<IngestStage | null>(null);
  const [stageMessage, setStageMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastFailedIngest, setLastFailedIngest] = useState<PendingIngest | null>(null);
  const [skippedCount, setSkippedCount] = useState(0);
  const [proposals, setProposals] = useState<ProposedFact[] | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const runExtract = async (payload: PendingIngest) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setExtracting(true);
    setActiveStage("fetching");
    setStageMessage(payload.githubUrl ? "fetching thread..." : "preparing note...");
    setError(null);
    setLastFailedIngest(null);
    try {
      const response = await ingestSourceStream(
        payload.cardId,
        {
          githubUrl: payload.githubUrl,
          rawText: payload.rawText,
          kind: "call_note",
          title: payload.githubUrl ? undefined : "pasted note",
          author: "you",
        },
        {
          signal: controller.signal,
          onStage: (stage, message) => {
            if (controller.signal.aborted) return;
            setActiveStage(stage);
            setStageMessage(message.trim() || STAGE_LABELS[stage]);
          },
        }
      );
      if (controller.signal.aborted) return;
      setSkippedCount(response.skippedCount);
      setProposals(response.proposals);
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(toUiErrorMessage(err, "could not extract facts"));
      setLastFailedIngest(payload);
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setExtracting(false);
        setActiveStage(null);
        setStageMessage(null);
      }
    }
  };

  const handleExtract = async () => {
    const trimmedUrl = githubUrl.trim();
    const trimmedText = rawText.trim();
    if (!trimmedUrl && !trimmedText) {
      setError("paste a note or enter a GitHub issue/PR URL first");
      setLastFailedIngest(null);
      return;
    }

    await runExtract({
      cardId: selectedCardId,
      githubUrl: trimmedUrl || undefined,
      rawText: trimmedUrl ? undefined : trimmedText,
    });
  };

  const handleSave = async () => {
    if (!proposals) return;
    setSaving(true);
    setError(null);
    setLastFailedIngest(null);
    try {
      await onSaveProposals(selectedCardId, proposals);
    } catch (err) {
      setError(toUiErrorMessage(err, "could not save facts"));
    } finally {
      setSaving(false);
    }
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
              setSelectedCardId(e.target.value);
              setProposals(null);
              setSkippedCount(0);
              setError(null);
              setLastFailedIngest(null);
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
            disabled={extracting}
            onClick={handleExtract}
            className="text-[12.5px] font-medium text-ink underline decoration-line hover:decoration-ink disabled:opacity-40 cursor-pointer"
          >
            {extracting ? "extracting..." : proposals ? "re-extract" : "extract facts"}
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

      {extracting && (
        <div
          role="status"
          aria-live="polite"
          className="mt-4 px-4 py-3 rounded-[10px] bg-subtle border border-line-subtle flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <span
              aria-hidden="true"
              className="w-1.5 h-1.5 rounded-full bg-ink shrink-0 animate-pulse"
            />
            <p className="text-[13px] text-ink-secondary truncate">
              {stageMessage ?? "fetching thread..."}
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0" aria-hidden="true">
            {STAGE_ORDER.map((stage, idx) => {
              const currentIdx = activeStage ? STAGE_ORDER.indexOf(activeStage) : 0;
              const reached = idx <= currentIdx;
              return (
                <span
                  key={stage}
                  className={`w-1.5 h-1.5 rounded-full transition-colors ${
                    reached ? "bg-ink" : "bg-line"
                  }`}
                />
              );
            })}
          </div>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-4 px-4 py-3 rounded-[10px] bg-amber-bg border border-amber-line/40 flex items-center justify-between gap-3"
        >
          <p className="text-[13.5px] text-amber-text">{error}</p>
          {lastFailedIngest && (
            <button
              type="button"
              disabled={extracting}
              onClick={() => runExtract(lastFailedIngest)}
              className="shrink-0 px-3 py-1.5 rounded-[8px] bg-surface border border-amber-line/50 text-[13px] font-medium text-amber-text hover:bg-highlight disabled:opacity-40 cursor-pointer"
            >
              retry
            </button>
          )}
        </div>
      )}

      {proposals && proposals.length === 0 && (
        <div className="mt-5 px-6 py-6 bg-surface border border-line rounded-[16px] shadow-card text-center">
          <p className="text-[14.5px] font-medium text-ink">no new facts found</p>
          {skippedCount > 0 && (
            <p className="mt-1 text-[13px] text-ink-muted">
              skipped {skippedCount} already-imported GitHub{" "}
              {skippedCount === 1 ? "message" : "messages"}.
            </p>
          )}
        </div>
      )}

      {proposals && proposals.length > 0 && (
        <div className="mt-5 bg-surface border border-line rounded-[16px] shadow-card overflow-hidden">
          <div className="px-6 py-4 border-b border-line-subtle flex items-center justify-between gap-4">
            <div className="flex items-center gap-2.5 text-[14px]">
              <span className="font-semibold text-ink">
                {proposals.length} {proposals.length === 1 ? "fact" : "facts"} found
              </span>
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
                disabled={acceptedCount === 0 || saving}
                onClick={handleSave}
                className="h-9 px-4 rounded-full bg-ink text-surface text-[13px] font-medium hover:bg-ink-hover disabled:opacity-40 transition-colors cursor-pointer"
              >
                {saving
                  ? "saving..."
                  : `+ save ${acceptedCount} ${acceptedCount === 1 ? "fact" : "facts"}`}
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
