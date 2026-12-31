"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { Card, CardDetailResponse, ProposedFact } from "@/lib/types";
import {
  commitProposals,
  createCard,
  editFact,
  getCardDetail,
  killFact,
  listCards,
  resolveConflict,
  searchFacts,
  undoFact,
} from "@/lib/api";
import {
  initialStateFromParams,
  screenToQueryString,
  type Screen,
} from "@/lib/workspace-navigation";

export const queryKeys = {
  cards: ["cards"] as const,
  cardDetail: (cardId: string) => ["card-detail", cardId] as const,
  search: (query: string) => ["search", query] as const,
};

export function useRecallWorkspace() {
  const queryClient = useQueryClient();
  const searchParams = useSearchParams();
  const initial = useMemo(() => initialStateFromParams(searchParams), [searchParams]);

  const [actionError, setActionError] = useState<string | null>(null);
  const [query, setQuery] = useState(initial.query);
  const [debouncedQuery, setDebouncedQuery] = useState(initial.query.trim());
  const [screen, setScreenState] = useState<Screen>(initial.screen);
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim());
    }, 200);
    return () => window.clearTimeout(timer);
  }, [query]);

  const syncUrl = useCallback((next: Screen, replace = false) => {
    if (typeof window === "undefined") return;
    const qs = screenToQueryString(next);
    const targetUrl = `${window.location.pathname}${qs}`;
    if (`${window.location.pathname}${window.location.search}` === targetUrl) {
      return;
    }
    if (replace) {
      window.history.replaceState(null, "", targetUrl);
    } else {
      window.history.pushState(null, "", targetUrl);
    }
  }, []);

  const setScreen = useCallback(
    (next: Screen, options?: { replace?: boolean }) => {
      setScreenState(next);
      syncUrl(next, options?.replace ?? false);
    },
    [syncUrl]
  );

  useEffect(() => {
    const onPopState = () => {
      const params = new URLSearchParams(window.location.search);
      setScreenState(initialStateFromParams(params).screen);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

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
  }, [screen.view, setScreen]);

  const cardsQuery = useQuery({
    queryKey: queryKeys.cards,
    queryFn: listCards,
  });

  const selectedCardId = screen.view === "home" ? null : screen.cardId;
  const detailQuery = useQuery({
    queryKey: queryKeys.cardDetail(selectedCardId ?? ""),
    queryFn: () => getCardDetail(selectedCardId!),
    enabled: selectedCardId !== null,
  });

  const searchQuery = useQuery({
    queryKey: queryKeys.search(debouncedQuery),
    queryFn: () => searchFacts(debouncedQuery, { limit: 20 }),
    enabled: debouncedQuery.length > 0 && screen.view === "home",
  });

  const applyDetailToCache = useCallback(
    (detail: CardDetailResponse) => {
      queryClient.setQueryData<CardDetailResponse>(
        queryKeys.cardDetail(detail.card.id),
        detail
      );
      queryClient.setQueryData<Card[]>(queryKeys.cards, (prev) => {
        if (!prev) return [detail.card];
        const exists = prev.some((c) => c.id === detail.card.id);
        if (!exists) return [detail.card, ...prev];
        return prev.map((c) => (c.id === detail.card.id ? detail.card : c));
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.cards });
      void queryClient.invalidateQueries({ queryKey: ["search"] });
    },
    [queryClient]
  );

  const createCardMutation = useMutation({
    mutationFn: ({ name, subtitle }: { name: string; subtitle: string }) =>
      createCard(name, subtitle),
    onSuccess: (created) => {
      queryClient.setQueryData<Card[]>(queryKeys.cards, (prev) =>
        prev ? [created, ...prev] : [created]
      );
      queryClient.setQueryData<CardDetailResponse>(queryKeys.cardDetail(created.id), {
        card: created,
        sources: [],
        facts: [],
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.cards });
      setQuery(created.name);
      setScreen({ view: "card", cardId: created.id });
    },
  });

  const commitMutation = useMutation({
    mutationFn: ({ cardId, proposals }: { cardId: string; proposals: ProposedFact[] }) =>
      commitProposals(cardId, proposals),
    onSuccess: (detail) => {
      applyDetailToCache(detail);
      setScreen({ view: "card", cardId: detail.card.id });
    },
  });

  const resolveConflictMutation = useMutation({
    mutationFn: ({
      conflictGroupId,
      winnerId,
    }: {
      conflictGroupId: string;
      winnerId: string;
    }) => resolveConflict(conflictGroupId, winnerId),
    onSuccess: applyDetailToCache,
  });

  const killFactMutation = useMutation({
    mutationFn: ({ factId, reason }: { factId: string; reason: string }) =>
      killFact(factId, reason),
    onSuccess: applyDetailToCache,
  });

  const editFactMutation = useMutation({
    mutationFn: ({
      factId,
      claim,
      lane,
    }: {
      factId: string;
      claim: string;
      lane?: string;
    }) => editFact(factId, claim, lane),
    onSuccess: (detail, variables) => {
      applyDetailToCache(detail);
      if (screen.view === "source" && screen.factId === variables.factId) {
        const replacement =
          detail.facts.find(
            (f) => f.replacesFactId === variables.factId && f.status !== "dead"
          ) ?? detail.facts.find((f) => f.replacesFactId === variables.factId);
        if (replacement) {
          setScreen(
            { view: "source", cardId: detail.card.id, factId: replacement.id },
            { replace: true }
          );
        }
      }
    },
  });

  const undoFactMutation = useMutation({
    mutationFn: (factId: string) => undoFact(factId),
    onSuccess: applyDetailToCache,
  });

  const cards = useMemo(() => cardsQuery.data ?? [], [cardsQuery.data]);
  const detailMatchesSelected =
    selectedCardId !== null && detailQuery.data?.card.id === selectedCardId;
  const sources = detailMatchesSelected ? detailQuery.data!.sources : [];
  const facts = detailMatchesSelected ? detailQuery.data!.facts : [];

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
    ? cards.find((c) => c.id === activeCardId) ??
      (detailQuery.data?.card.id === activeCardId ? detailQuery.data.card : undefined)
    : undefined;

  const queryError =
    screen.view !== "home" && detailQuery.error
      ? detailQuery.error instanceof Error
        ? detailQuery.error.message
        : "could not load card"
      : cardsQuery.error
      ? cardsQuery.error instanceof Error
        ? cardsQuery.error.message
        : "could not reach backend API"
      : null;

  const error = actionError ?? queryError;

  const handleCreateCard = async (name: string, subtitle: string) => {
    setActionError(null);
    await createCardMutation.mutateAsync({ name, subtitle });
  };

  const handleSaveProposals = async (cardId: string, proposals: ProposedFact[]) => {
    setActionError(null);
    await commitMutation.mutateAsync({ cardId, proposals });
  };

  const handleResolveConflict = async (winnerId: string, conflictGroupId: string) => {
    setActionError(null);
    try {
      await resolveConflictMutation.mutateAsync({ conflictGroupId, winnerId });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "could not resolve conflict");
    }
  };

  const handleKillFact = async (factId: string, reason = "") => {
    setActionError(null);
    await killFactMutation.mutateAsync({ factId, reason });
  };

  const handleEditFact = async (factId: string, claim: string, lane?: string) => {
    setActionError(null);
    await editFactMutation.mutateAsync({ factId, claim, lane });
  };

  const handleUndoFact = async (factId: string) => {
    setActionError(null);
    await undoFactMutation.mutateAsync(factId);
  };

  return {
    cards,
    filteredCards,
    sources,
    facts,
    activeCard,
    loadingCards: cardsQuery.isLoading,
    loadingDetail: selectedCardId !== null && detailQuery.isLoading && !detailMatchesSelected,
    searchResults: debouncedQuery.length > 0 ? searchQuery.data?.results ?? [] : [],
    searchingFacts: debouncedQuery.length > 0 && screen.view === "home" && searchQuery.isFetching,
    searchError:
      searchQuery.error instanceof Error ? searchQuery.error.message : null,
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
