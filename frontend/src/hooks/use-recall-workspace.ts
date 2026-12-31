"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import type { Card, CardDetailResponse, Fact, ProposedFact, Source } from "@/lib/types";
import {
  commitProposals,
  createCard,
  editFact,
  getCardDetail,
  killFact,
  listCards,
  resolveConflict,
  undoFact,
} from "@/lib/api";
import { initialStateFromParams, type Screen } from "@/lib/workspace-navigation";

export function useRecallWorkspace() {
  const searchParams = useSearchParams();
  const initial = useMemo(() => initialStateFromParams(searchParams), [searchParams]);

  const [cards, setCards] = useState<Card[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [facts, setFacts] = useState<Fact[]>([]);
  const [loadingCards, setLoadingCards] = useState(true);
  const [settledCardId, setSettledCardId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState(initial.query);
  const [screen, setScreen] = useState<Screen>(initial.screen);
  const searchRef = useRef<HTMLInputElement>(null);
  const skipNextFetchCardIdRef = useRef<string | null>(null);

  const applyDetail = useCallback((detail: CardDetailResponse) => {
    setCards((prev) => {
      const exists = prev.some((c) => c.id === detail.card.id);
      if (!exists) return [detail.card, ...prev];
      return prev.map((c) => (c.id === detail.card.id ? detail.card : c));
    });
    setSources(detail.sources);
    setFacts(detail.facts);
    setSettledCardId(detail.card.id);
  }, []);

  const selectedCardId = screen.view === "home" ? null : screen.cardId;
  const loadingDetail =
    selectedCardId !== null && settledCardId !== selectedCardId;

  useEffect(() => {
    let cancelled = false;
    listCards()
      .then((loaded) => {
        if (cancelled) return;
        setCards(loaded);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "could not reach backend API");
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
    if (skipNextFetchCardIdRef.current === selectedCardId) {
      skipNextFetchCardIdRef.current = null;
      return;
    }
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
        if (!cancelled) setSettledCardId(selectedCardId);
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
    setSettledCardId(created.id);
    if (selectedCardId !== created.id) {
      skipNextFetchCardIdRef.current = created.id;
    }
    setQuery(created.name);
    setScreen({ view: "card", cardId: created.id });
  };

  const handleSaveProposals = async (cardId: string, proposals: ProposedFact[]) => {
    const detail = await commitProposals(cardId, proposals);
    applyDetail(detail);
    if (selectedCardId !== cardId) {
      skipNextFetchCardIdRef.current = cardId;
    }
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

  const handleKillFact = async (factId: string, reason = "") => {
    setError(null);
    const detail = await killFact(factId, reason);
    applyDetail(detail);
  };

  const handleEditFact = async (factId: string, claim: string, lane?: string) => {
    setError(null);
    const detail = await editFact(factId, claim, lane);
    applyDetail(detail);
    if (screen.view === "source" && screen.factId === factId) {
      const replacement =
        detail.facts.find(
          (f) => f.replacesFactId === factId && f.status !== "dead"
        ) ?? detail.facts.find((f) => f.replacesFactId === factId);
      if (replacement) {
        setScreen({ view: "source", cardId: detail.card.id, factId: replacement.id });
      }
    }
  };

  const handleUndoFact = async (factId: string) => {
    setError(null);
    const detail = await undoFact(factId);
    applyDetail(detail);
  };

  return {
    cards,
    filteredCards,
    sources,
    facts,
    activeCard,
    loadingCards,
    loadingDetail,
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
  };
}
