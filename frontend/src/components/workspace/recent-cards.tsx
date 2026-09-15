"use client";

import type { Card } from "@/lib/types";

interface RecentCardsProps {
  cards: Card[];
  query: string;
  onSelectCard: (card: Card) => void;
}

export function RecentCards({ cards, query, onSelectCard }: RecentCardsProps) {
  return (
    <div className="w-full max-w-[640px] mx-auto px-6 pt-4">
      <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em] mb-2">
        recent
      </h2>
      <div className="divide-y divide-line-subtle border-t border-line-subtle">
        {cards.length === 0 ? (
          <p className="py-8 text-[14px] text-ink-muted text-center">
            no cards match &ldquo;{query}&rdquo;
          </p>
        ) : (
          cards.map((card) => (
            <button
              key={card.id}
              type="button"
              onClick={() => onSelectCard(card)}
              className="w-full py-4 flex items-start justify-between gap-4 text-left hover:bg-subtle/60 -mx-3 px-3 rounded-[10px] transition-colors cursor-pointer"
            >
              <div className="min-w-0">
                <p className="text-[15.5px] font-medium text-ink">{card.name}</p>
                <p className="mt-0.5 text-[13.5px] text-ink-muted truncate">
                  {card.summary}
                </p>
              </div>
              <span className="text-[13px] text-ink-muted shrink-0 pt-0.5">
                {card.lastUpdated}
              </span>
            </button>
          ))
        )}
      </div>
    </div>
  );
}
