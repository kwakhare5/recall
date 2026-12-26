"use client";

import { useState } from "react";
import { Plus } from "lucide-react";
import type { Card } from "@/lib/types";

interface RecentCardsProps {
  cards: Card[];
  query: string;
  loading?: boolean;
  onSelectCard: (card: Card) => void;
  onCreateCard: (name: string, subtitle: string) => Promise<void>;
}

export function RecentCards({
  cards,
  query,
  loading = false,
  onSelectCard,
  onCreateCard,
}: RecentCardsProps) {
  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [subtitle, setSubtitle] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const isTrulyEmpty = !loading && cards.length === 0 && !query.trim();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setCreating(true);
    setCreateError(null);
    try {
      await onCreateCard(trimmed, subtitle.trim());
      setName("");
      setSubtitle("");
      setShowCreate(false);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "could not create card");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="w-full max-w-[640px] mx-auto px-6 pt-4">
      <div className="flex items-center justify-between mb-2">
        <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em]">
          recent
        </h2>
        {!isTrulyEmpty && (
          <button
            type="button"
            onClick={() => setShowCreate((prev) => !prev)}
            className="inline-flex items-center gap-1 text-[12.5px] font-medium text-ink-secondary hover:text-ink cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" />
            new card
          </button>
        )}
      </div>

      {(showCreate || isTrulyEmpty) && (
        <form
          onSubmit={handleSubmit}
          className="mb-4 p-4 bg-surface border border-line rounded-[14px] shadow-card space-y-3"
        >
          <div>
            <p className="text-[14.5px] font-medium text-ink">
              {isTrulyEmpty ? "create your first card" : "new card"}
            </p>
            {isTrulyEmpty && (
              <p className="mt-0.5 text-[13px] text-ink-muted">
                start a card for a project or topic, then add a note or GitHub URL.
              </p>
            )}
          </div>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="card name (e.g. auth rewrite)"
            className="w-full h-9 px-3 rounded-[8px] border border-line bg-surface text-[14px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted"
          />
          <input
            type="text"
            value={subtitle}
            onChange={(e) => setSubtitle(e.target.value)}
            placeholder="optional short description"
            className="w-full h-9 px-3 rounded-[8px] border border-line-subtle bg-subtle text-[13.5px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-line"
          />
          {createError && (
            <p className="text-[13px] text-amber-text">{createError}</p>
          )}
          <div className="flex items-center justify-end gap-2">
            {!isTrulyEmpty && (
              <button
                type="button"
                onClick={() => setShowCreate(false)}
                className="h-8 px-3 rounded-[8px] text-[13px] text-ink-secondary hover:text-ink cursor-pointer"
              >
                cancel
              </button>
            )}
            <button
              type="submit"
              disabled={creating || !name.trim()}
              className="h-8 px-4 rounded-full bg-ink text-surface text-[13px] font-medium hover:bg-ink-hover disabled:opacity-40 cursor-pointer"
            >
              {creating ? "creating..." : "new card"}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <p className="py-8 text-[14px] text-ink-muted text-center border-t border-line-subtle">
          loading cards...
        </p>
      ) : isTrulyEmpty ? null : (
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
                    {card.summary || "no facts yet"}
                  </p>
                </div>
                <span className="text-[13px] text-ink-muted shrink-0 pt-0.5">
                  {card.lastUpdated}
                </span>
              </button>
            ))
          )}
        </div>
      )}
    </div>
  );
}
