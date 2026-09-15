"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type { Card, Fact, ProposedFact, Source } from "@/lib/types";
import { INITIAL_CARDS, INITIAL_FACTS, INITIAL_SOURCES } from "@/lib/mock-data";
import {
  applyAcceptedProposals,
  getClaimChain,
  resolveConflictFacts,
} from "@/lib/fact-actions";
import { TopBar } from "@/components/brand/top-bar";
import { CardView } from "@/components/card/card-view";
import { AddThreadView } from "@/components/thread/add-thread-view";
import { SourceProofView } from "@/components/proof/source-proof-view";
import { TimelineView } from "@/components/proof/timeline-view";
import { SearchBar } from "./search-bar";
import { RecentCards } from "./recent-cards";

type Screen =
  | { view: "home" }
  | { view: "card"; cardId: string }
  | { view: "add"; cardId: string }
  | { view: "source"; cardId: string; factId: string }
  | { view: "timeline"; cardId: string; factId: string };

function initialStateFromParams(params: URLSearchParams): {
  query: string;
  screen: Screen;
} {
  const cardParam = params.get("card");
  const factParam = params.get("fact");
  const viewParam = params.get("view");
  if (!cardParam) return { query: "", screen: { view: "home" } };
  if (factParam && viewParam === "timeline") {
    return {
      query: cardParam,
      screen: { view: "timeline", cardId: cardParam, factId: factParam },
    };
  }
  if (factParam) {
    return {
      query: cardParam,
      screen: { view: "source", cardId: cardParam, factId: factParam },
    };
  }
  return { query: cardParam, screen: { view: "card", cardId: cardParam } };
}

export function RecallWorkspace() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const initial = useMemo(() => initialStateFromParams(searchParams), [searchParams]);

  const [cards, setCards] = useState<Card[]>(INITIAL_CARDS);
  const [sources, setSources] = useState<Source[]>(INITIAL_SOURCES);
  const [facts, setFacts] = useState<Fact[]>(INITIAL_FACTS);
  const [query, setQuery] = useState(initial.query);
  const [screen, setScreen] = useState<Screen>(initial.screen);
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (screen.view !== "home" && screen.view !== "card") {
          setScreen({ view: "home" });
        }
        setTimeout(() => searchRef.current?.focus(), 0);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [screen.view]);

  const filteredCards = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return cards;
    return cards.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.subtitle.toLowerCase().includes(q) ||
        c.summary.toLowerCase().includes(q)
    );
  }, [cards, query]);

  const activeCardId = screen.view === "home" ? cards[0]?.id ?? "api-gateway" : screen.cardId;
  const activeCard = cards.find((c) => c.id === activeCardId) ?? cards[0];
  const cardFacts = facts.filter((f) => f.cardId === activeCard.id);
  const cardSources = sources.filter((s) => s.cardId === activeCard.id);

  const handleSaveProposals = (
    cardId: string,
    rawText: string,
    githubUrl: string,
    proposals: ProposedFact[]
  ) => {
    const result = applyAcceptedProposals({
      cards,
      sources,
      facts,
      cardId,
      rawText,
      githubUrl,
      proposals,
    });
    if (!result) return;
    setCards(result.cards);
    setSources(result.sources);
    setFacts(result.facts);
    setScreen({ view: "card", cardId });
  };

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
        onAddThread={() => setScreen({ view: "add", cardId: activeCard.id })}
        rightSlot={
          screen.view === "add" ? (
            <span className="text-[13px] text-ink-muted">review before saving</span>
          ) : undefined
        }
      />

      <main className="flex-1 pt-10 pb-20">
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
          <RecentCards
            cards={filteredCards}
            query={query}
            onSelectCard={(card) => {
              setQuery(card.name);
              setScreen({ view: "card", cardId: card.id });
            }}
          />
        )}

        {screen.view === "card" && (
          <div className="px-6">
            <CardView
              card={activeCard}
              facts={cardFacts}
              sources={cardSources}
              onOpenSource={openSource}
              onOpenTimeline={openTimeline}
              onResolveConflict={(winnerId, conflictGroupId) =>
                setFacts((prev) => resolveConflictFacts(prev, winnerId, conflictGroupId))
              }
            />
          </div>
        )}

        {screen.view === "add" && (
          <AddThreadView
            cards={cards}
            activeCardId={screen.cardId}
            existingFacts={facts}
            onBack={() => setScreen({ view: "card", cardId: screen.cardId })}
            onSaveProposals={handleSaveProposals}
          />
        )}

        {screen.view === "source" && (() => {
          const fact = facts.find((f) => f.id === screen.factId);
          const source = fact ? sources.find((s) => s.id === fact.sourceId) : undefined;
          const replaced = fact?.replacesFactId
            ? facts.find((f) => f.id === fact.replacesFactId)
            : undefined;
          if (!fact || !source) return null;
          return (
            <SourceProofView
              card={activeCard}
              fact={fact}
              source={source}
              replacedFact={replaced}
              onBack={() => setScreen({ view: "card", cardId: activeCard.id })}
            />
          );
        })()}

        {screen.view === "timeline" && (() => {
          const fact = facts.find((f) => f.id === screen.factId);
          if (!fact) return null;
          return (
            <TimelineView
              card={activeCard}
              focusFact={fact}
              chain={getClaimChain(facts, fact)}
              sources={cardSources}
              onBack={() => setScreen({ view: "card", cardId: activeCard.id })}
              onOpenSource={openSource}
            />
          );
        })()}
      </main>
    </div>
  );
}
