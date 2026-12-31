"use client";

import type { SearchResultItem } from "@/lib/types";

interface SearchResultsProps {
  query: string;
  results: SearchResultItem[];
  loading: boolean;
  error: string | null;
  onSelectResult: (result: SearchResultItem) => void;
}

export function SearchResults({
  query,
  results,
  loading,
  error,
  onSelectResult,
}: SearchResultsProps) {
  if (!query.trim()) return null;

  return (
    <div className="w-full max-w-[640px] mx-auto px-6 pt-6">
      <div className="flex items-center gap-2 mb-2">
        <h2 className="text-[12px] font-medium text-ink-muted tracking-[0.01em]">
          matching facts
        </h2>
        {!loading && !error && (
          <span className="px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11.5px] font-medium text-ink-secondary">
            {results.length}
          </span>
        )}
      </div>

      {error ? (
        <p className="py-3 px-4 rounded-[10px] bg-amber-bg border border-amber-line/40 text-[13px] text-amber-text">
          {error}
        </p>
      ) : loading && results.length === 0 ? (
        <p className="py-6 text-[13.5px] text-ink-muted text-center border-t border-line-subtle">
          searching facts...
        </p>
      ) : results.length === 0 ? (
        <p className="py-6 text-[13.5px] text-ink-muted text-center border-t border-line-subtle">
          no facts match &ldquo;{query.trim()}&rdquo;
        </p>
      ) : (
        <div className="divide-y divide-line-subtle border-t border-line-subtle">
          {results.map((item) => {
            const isDead = item.status === "dead";
            const isConflict = item.status === "conflict";
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectResult(item)}
                className="w-full py-3.5 text-left hover:bg-subtle/60 -mx-3 px-3 rounded-[10px] transition-colors cursor-pointer"
              >
                <div className="flex items-center flex-wrap gap-2">
                  <span
                    className={`text-[14.5px] leading-[1.4] ${
                      isDead ? "text-ink-muted line-through" : "font-medium text-ink"
                    }`}
                  >
                    {item.claim}
                  </span>
                  {isConflict && (
                    <span className="px-1.5 py-0.5 rounded-[5px] bg-amber-bg text-[11px] font-medium text-amber-text">
                      conflict
                    </span>
                  )}
                  {isDead && (
                    <span className="px-1.5 py-0.5 rounded-[5px] bg-subtle text-[11px] font-medium text-ink-muted">
                      dead
                    </span>
                  )}
                </div>
                <p className="mt-1 text-[12.5px] text-ink-muted truncate">
                  {item.cardName} · {item.lane} · {item.author} · {item.dateLabel}
                </p>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
