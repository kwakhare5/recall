"use client";

import { ArrowLeft, ArrowLeftRight, ExternalLink, FileText } from "lucide-react";
import type { Card, Fact, Source } from "@/lib/types";
import { sourceKindLabel } from "@/components/brand/source-icon";

interface SourceProofViewProps {
  card: Card;
  fact: Fact;
  source: Source;
  replacedFact?: Fact;
  onBack: () => void;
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
}: SourceProofViewProps) {
  const proofBody = fact.messageBody ?? source.body;
  const proofUrl = fact.messageUrl ?? source.url;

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
