import type {
  Card,
  CardDetailResponse,
  FactStatus,
  IngestResponse,
  ProposedFact,
  SearchResponse,
} from "./types";

const API_BASE = "/api/recall";

export async function readErrorMessage(response: Response): Promise<string> {
  let message = `request failed (${response.status})`;
  try {
    const payload = (await response.json()) as { detail?: string };
    if (typeof payload.detail === "string" && payload.detail.trim()) {
      message = payload.detail;
    }
  } catch {
    // Keep status fallback message when body is not JSON.
  }
  return message;
}

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
  });

  if (!response.ok) {
    throw new Error(await readErrorMessage(response));
  }

  return (await response.json()) as T;
}

export function listCards(): Promise<Card[]> {
  return apiRequest<Card[]>("/cards");
}

export function createCard(name: string, subtitle = ""): Promise<Card> {
  return apiRequest<Card>("/cards", {
    method: "POST",
    body: JSON.stringify({ name, subtitle }),
  });
}

export function getCardDetail(cardId: string): Promise<CardDetailResponse> {
  return apiRequest<CardDetailResponse>(`/cards/${encodeURIComponent(cardId)}`);
}

export function ingestSource(
  cardId: string,
  payload: {
    githubUrl?: string;
    rawText?: string;
    kind?: "call_note" | "slack" | "email";
    title?: string;
    author?: string;
    date?: string;
  }
): Promise<IngestResponse> {
  return apiRequest<IngestResponse>(`/cards/${encodeURIComponent(cardId)}/ingest`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function commitProposals(
  cardId: string,
  proposals: ProposedFact[]
): Promise<CardDetailResponse> {
  return apiRequest<CardDetailResponse>(`/cards/${encodeURIComponent(cardId)}/commit`, {
    method: "POST",
    body: JSON.stringify({ proposals }),
  });
}

export function resolveConflict(
  groupId: string,
  winnerFactId: string
): Promise<CardDetailResponse> {
  return apiRequest<CardDetailResponse>(
    `/conflicts/${encodeURIComponent(groupId)}/resolve`,
    {
      method: "POST",
      body: JSON.stringify({ winnerFactId }),
    }
  );
}

export function killFact(
  factId: string,
  reason = ""
): Promise<CardDetailResponse> {
  return apiRequest<CardDetailResponse>(
    `/facts/${encodeURIComponent(factId)}/kill`,
    {
      method: "POST",
      body: JSON.stringify({ reason }),
    }
  );
}

export function editFact(
  factId: string,
  claim: string,
  lane?: string
): Promise<CardDetailResponse> {
  const payload: { claim: string; lane?: string } = { claim };
  if (lane !== undefined && lane.trim() !== "") {
    payload.lane = lane;
  }
  return apiRequest<CardDetailResponse>(
    `/facts/${encodeURIComponent(factId)}/edit`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function undoFact(factId: string): Promise<CardDetailResponse> {
  return apiRequest<CardDetailResponse>(
    `/facts/${encodeURIComponent(factId)}/undo`,
    {
      method: "POST",
    }
  );
}

export function searchFacts(
  query: string,
  options?: {
    cardId?: string;
    lane?: string;
    status?: FactStatus;
    limit?: number;
    semantic?: boolean;
  }
): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query });
  if (options?.cardId) params.set("card_id", options.cardId);
  if (options?.lane) params.set("lane", options.lane);
  if (options?.status) params.set("status", options.status);
  if (options?.limit) params.set("limit", String(options.limit));
  if (options?.semantic) params.set("semantic", "true");
  return apiRequest<SearchResponse>(`/search?${params.toString()}`);
}
