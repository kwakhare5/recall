"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type { Card, CardDetailResponse, Fact, ProposedFact, Source } from "@/lib/types";
import {
  commitProposals,
  createCard,
  getCardDetail,
  listCards,
  resolveConflict,
} from "@/lib/api";
import { getClaimChain } from "@/lib/fact-actions";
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
      query: "",
      screen: { view: "timeline", cardId: cardParam, factId: factParam },
    };
  }
  if (factParam) {
    return {
      query: "",
      screen: { view: "source", cardId: cardParam, factId: factParam },
    };
  }
  return { query: "", screen: { view: "card", cardId: cardParam } };
}

export function RecallWorkspace() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const initial = useMemo(() => initialStateFromParams(searchParams), [searchParams]);

  const [cards, setCards] = useState<Card[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [facts, setFacts] = useState<Fact[]>([]);
  const [loadingCards, setLoadingCards] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState(initial.query);
  const [screen, setScreen] = useState<Screen>(initial.screen);
  const searchRef = useRef<HTMLInputElement>(null);

  const applyDetail = useCallback((detail: CardDetailResponse) => {
    setCards((prev) => {
      const exists = prev.some((c) => c.id === detail.card.id);
      if (!exists) return [detail.card, ...prev];
      return prev.map((c) => (c.id === detail.card.id ? detail.card : c));
    });
    setSources(detail.sources);
    setFacts(detail.facts);
  }, []);

  const selectedCardId = screen.view === "home" ? null : screen.cardId;

  useEffect(() => {
    let cancelled = false;
    listCards()
      .then((loaded) => {
        if (cancelled) return;
        setCards(loaded);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(
          err instanceof Error
            ? err.message
            : "could not reach backend API"
        );
      })
      .finally(() => {
        if (!cancelled) setLoadingCards(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!selectedCardId) return;
    let cancelled = false;
    getCardDetail(selectedCardId)
      .then((detail) => {
        if (cancelled) return;
        applyDetail(detail);
        setError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "could not load card");
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedCardId, applyDetail]);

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

  const activeCardId = screen.view === "home" ? cards[0]?.id : screen.cardId;
  const activeCard = activeCardId
    ? cards.find((c) => c.id === activeCardId)
    : undefined;

  const handleCreateCard = async (name: string, subtitle: string) => {
    const created = await createCard(name, subtitle);
    setCards((prev) => [created, ...prev]);
    setSources([]);
    setFacts([]);
    setQuery(created.name);
    setScreen({ view: "card", cardId: created.id });
  };

  const handleSaveProposals = async (cardId: string, proposals: ProposedFact[]) => {
    const detail = await commitProposals(cardId, proposals);
    applyDetail(detail);
    setScreen({ view: "card", cardId });
  };

  const handleResolveConflict = async (winnerId: string, conflictGroupId: string) => {
    setError(null);
    try {
      const detail = await resolveConflict(conflictGroupId, winnerId);
      applyDetail(detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : "could not resolve conflict");
    }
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
            <p className="px-4 py-3 rounded-[10px] bg-red-50 border border-red-200 text-[13.5px] text-red-700">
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
        )}

        {screen.view === "card" && (
          <div className="px-6">
            {loadingDetail && !activeCard ? (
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
              />
            ) : null}
          </div>
        )}

        {screen.view === "add" && activeCard && (
          <AddThreadView
            cards={cards}
            activeCardId={screen.cardId}
            onBack={() => setScreen({ view: "card", cardId: screen.cardId })}
            onSaveProposals={handleSaveProposals}
          />
        )}

        {screen.view === "source" && activeCard && (() => {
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

        {screen.view === "timeline" && activeCard && (() => {
          const fact = facts.find((f) => f.id === screen.factId);
          if (!fact) return null;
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
        })()}
      </main>
    </div>
  );
}
