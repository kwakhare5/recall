export type FactStatus = "live" | "dead" | "conflict";

export type SourceKind = "github_pr" | "github_issue" | "call_note" | "slack" | "email";

export type JudgmentKind = "kill" | "confirm" | "conflict" | "unrelated";

export interface Source {
  id: string;
  cardId: string;
  kind: SourceKind;
  title: string;
  author: string;
  date: string; // ISO YYYY-MM-DD
  dateLabel: string; // e.g. "14 jan"
  url?: string;
  body: string;
}

export interface Fact {
  id: string;
  cardId: string;
  sourceId: string;
  claim: string;
  lane: string; // short lowercase label e.g. "auth", "rate limit", "deploy"
  author: string;
  date: string; // ISO YYYY-MM-DD
  dateLabel: string; // e.g. "14 jan"
  status: FactStatus;
  evidenceQuote: string;
  evidenceStart?: number;
  evidenceEnd?: number;
  evidenceVerified: boolean;
  messageBody?: string;
  messageAuthor?: string;
  messageDate?: string;
  messageDateLabel?: string;
  messageUrl?: string;
  replacesFactId?: string;
  killedByFactId?: string;
  killedDateLabel?: string;
  killedReason?: string;
  killedOnDate?: string;
  resolvedBy?: "ai" | "human";
  conflictGroupId?: string;
  canUndo?: boolean;
}

export interface Card {
  id: string;
  name: string;
  subtitle: string;
  summary: string;
  lastUpdated: string;
  lastQuote: {
    text: string;
    author: string;
    sourceId: string;
    sourceLabel: string;
    dateLabel: string;
  };
}

export interface ProposedFact {
  id: string;
  sourceId: string;
  sourceMessageId: string;
  claim: string;
  lane: string;
  author: string;
  date: string; // ISO YYYY-MM-DD
  dateLabel: string;
  sourceLabel: string;
  evidenceQuote: string;
  evidenceStart: number | null;
  evidenceEnd: number | null;
  evidenceVerified: boolean;
  judgment: JudgmentKind;
  reason?: string;
  targetFactId?: string;
  targetClaim?: string;
  targetDateLabel?: string;
  accepted: boolean;
  keepBoth: boolean;
  proposalToken?: string;
}

export interface CardDetailResponse {
  card: Card;
  sources: Source[];
  facts: Fact[];
}

export interface IngestResponse {
  sourceId: string;
  reusedSource: boolean;
  skippedCount: number;
  proposals: ProposedFact[];
}

export interface SearchResultItem {
  id: string;
  cardId: string;
  cardName: string;
  sourceId: string;
  sourceTitle: string;
  sourceUrl?: string | null;
  claim: string;
  lane: string;
  author: string;
  date: string;
  dateLabel: string;
  status: FactStatus;
  evidenceQuote: string;
  evidenceVerified: boolean;
  score: number;
  messageUrl?: string;
}

export interface SearchResponse {
  query: string;
  semantic: boolean;
  results: SearchResultItem[];
}
