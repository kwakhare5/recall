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
  evidenceVerified: boolean;
  replacesFactId?: string;
  killedByFactId?: string;
  killedDateLabel?: string;
  resolvedBy?: "ai" | "human";
  conflictGroupId?: string;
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
  claim: string;
  lane: string;
  author: string;
  dateLabel: string;
  sourceLabel: string;
  evidenceQuote: string;
  judgment: JudgmentKind;
  targetFactId?: string;
  targetClaim?: string;
  targetDateLabel?: string;
  accepted: boolean;
  keepBoth: boolean;
}
