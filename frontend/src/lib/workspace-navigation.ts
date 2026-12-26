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
