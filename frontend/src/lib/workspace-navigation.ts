export type Screen =
  | { view: "home" }
  | { view: "card"; cardId: string }
  | { view: "add"; cardId: string }
  | { view: "source"; cardId: string; factId: string }
  | { view: "timeline"; cardId: string; factId: string };

export function initialStateFromParams(params: URLSearchParams): {
  query: string;
  screen: Screen;
} {
  const cardParam = params.get("card");
  const factParam = params.get("fact");
  const viewParam = params.get("view");
  if (!cardParam) return { query: "", screen: { view: "home" } };
  if (viewParam === "add") {
    return {
      query: "",
      screen: { view: "add", cardId: cardParam },
    };
  }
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

export function screenToQueryString(screen: Screen): string {
  if (screen.view === "home") return "";
  const params = new URLSearchParams();
  params.set("card", screen.cardId);
  params.set("view", screen.view);
  if (screen.view === "source" || screen.view === "timeline") {
    params.set("fact", screen.factId);
  }
  return `?${params.toString()}`;
}
