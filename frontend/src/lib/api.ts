import type {
  Card,
  CardDetailResponse,
  IngestResponse,
  ProposedFact,
} from "./types";

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(
  /\/+$/,
  ""
);

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
  });

  if (!response.ok) {
    let message = `request failed (${response.status})`;
    try {
      const payload = (await response.json()) as { detail?: string };
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        message = payload.detail;
      }
    } catch {
      // Keep status fallback message when body is not JSON.
    }
    throw new Error(message);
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
