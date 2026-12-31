"use client";

import { useRouter } from "next/navigation";
import type { Fact } from "@/lib/types";
import { getClaimChain } from "@/lib/fact-actions";
import { useRecallWorkspace } from "@/hooks/use-recall-workspace";
import { TopBar } from "@/components/brand/top-bar";
import { CardView } from "@/components/card/card-view";
import { AddThreadView } from "@/components/thread/add-thread-view";
import { SourceProofView } from "@/components/proof/source-proof-view";
import { TimelineView } from "@/components/proof/timeline-view";
import { SearchBar } from "./search-bar";
import { SearchResults } from "./search-results";
import { RecentCards } from "./recent-cards";

export function RecallWorkspace() {
  const router = useRouter();
  const {
    cards,
    filteredCards,
    sources,
    facts,
    activeCard,
    loadingCards,
    loadingDetail,
    searchResults,
    searchingFacts,
    searchError,
    error,
    query,
    setQuery,
    screen,
    setScreen,
    searchRef,
    handleCreateCard,
    handleSaveProposals,
    handleResolveConflict,
    handleKillFact,
    handleEditFact,
    handleUndoFact,
  } = useRecallWorkspace();

  const openSource = (fact: Fact) =>
    setScreen({ view: "source", cardId: fact.cardId, factId: fact.id });

  const openTimeline = (fact: Fact) =>
    setScreen({ view: "timeline", cardId: fact.cardId, factId: fact.id });

  return (
    <div className="min-h-screen flex flex-col bg-canvas">
      <TopBar
        onGoHome={() => {
          if (screen.view === "home") {
            router.push("/");
          } else {
            setQuery("");
            setScreen({ view: "home" });
          }
        }}
        onAddThread={() => {
          if (activeCard) {
            setScreen({ view: "add", cardId: activeCard.id });
          } else {
            setScreen({ view: "home" });
          }
        }}
        rightSlot={
          screen.view === "add" ? (
            <span className="text-[13px] text-ink-muted">review before saving</span>
          ) : undefined
        }
      />

      <main className="flex-1 pt-10 pb-20">
        {error && (
          <div className="w-full max-w-[640px] mx-auto px-6 mb-4">
            <p className="px-4 py-3 rounded-[10px] bg-amber-bg border border-amber-line/40 text-[13.5px] text-amber-text">
              {error}
            </p>
          </div>
        )}

        {(screen.view === "home" || screen.view === "card") && (
          <SearchBar
            inputRef={searchRef}
            value={query}
            onChange={(value) => {
              setQuery(value);
              if (screen.view === "card" && value.trim() === "") {
                setScreen({ view: "home" });
              }
            }}
            onSubmit={() => {
              if (filteredCards[0]) {
                setScreen({ view: "card", cardId: filteredCards[0].id });
              }
            }}
          />
        )}

        {screen.view === "home" && (
          <>
            <RecentCards
              cards={filteredCards}
              query={query}
              loading={loadingCards}
              onSelectCard={(card) => {
                setQuery(card.name);
                setScreen({ view: "card", cardId: card.id });
              }}
              onCreateCard={handleCreateCard}
            />
            <SearchResults
              query={query}
              results={searchResults}
              loading={searchingFacts}
              error={searchError}
              onSelectResult={(result) =>
                setScreen({
                  view: "source",
                  cardId: result.cardId,
                  factId: result.id,
                })
              }
            />
          </>
        )}

        {screen.view === "card" && (
          <div className="px-6">
            {loadingDetail ? (
              <p className="py-12 text-[14px] text-ink-muted text-center">
                loading card...
              </p>
            ) : activeCard ? (
              <CardView
                card={activeCard}
                facts={facts.filter((f) => f.cardId === activeCard.id)}
                sources={sources.filter((s) => s.cardId === activeCard.id)}
                onOpenSource={openSource}
                onOpenTimeline={openTimeline}
                onResolveConflict={handleResolveConflict}
                onKillFact={handleKillFact}
                onEditFact={handleEditFact}
                onUndoFact={handleUndoFact}
                mode={screen.tab ?? "card"}
                onModeChange={(tab) =>
                  setScreen({ view: "card", cardId: activeCard.id, tab })
                }
              />
            ) : null}
          </div>
        )}

        {screen.view === "add" &&
          (loadingDetail && !activeCard ? (
            <p className="py-12 text-[14px] text-ink-muted text-center">
              loading card...
            </p>
          ) : activeCard ? (
            <AddThreadView
              cards={cards}
              activeCardId={screen.cardId}
              onBack={() => setScreen({ view: "card", cardId: screen.cardId })}
              onSaveProposals={handleSaveProposals}
            />
          ) : null)}

        {screen.view === "source" &&
          (loadingDetail && !activeCard ? (
            <p className="py-12 text-[14px] text-ink-muted text-center">
              loading card...
            </p>
          ) : activeCard ? (() => {
            const fact = facts.find((f) => f.id === screen.factId);
            const source = fact ? sources.find((s) => s.id === fact.sourceId) : undefined;
            const replaced = fact?.replacesFactId
              ? facts.find((f) => f.id === fact.replacesFactId)
              : undefined;
            if (!fact || !source) {
              return loadingDetail ? (
                <p className="py-12 text-[14px] text-ink-muted text-center">
                  loading card...
                </p>
              ) : null;
            }
            return (
              <SourceProofView
                key={fact.id}
                card={activeCard}
                fact={fact}
                source={source}
                replacedFact={replaced}
                onBack={() => setScreen({ view: "card", cardId: activeCard.id })}
                onKillFact={handleKillFact}
                onEditFact={handleEditFact}
                onUndoFact={handleUndoFact}
              />
            );
          })() : null)}

        {screen.view === "timeline" &&
          (loadingDetail && !activeCard ? (
            <p className="py-12 text-[14px] text-ink-muted text-center">
              loading card...
            </p>
          ) : activeCard ? (() => {
            const fact = facts.find((f) => f.id === screen.factId);
            if (!fact) {
              return loadingDetail ? (
                <p className="py-12 text-[14px] text-ink-muted text-center">
                  loading card...
                </p>
              ) : null;
            }
            return (
              <TimelineView
                card={activeCard}
                focusFact={fact}
                chain={getClaimChain(facts, fact)}
                sources={sources.filter((s) => s.cardId === activeCard.id)}
                onBack={() => setScreen({ view: "card", cardId: activeCard.id })}
                onOpenSource={openSource}
              />
            );
          })() : null)}
      </main>
    </div>
  );
}
