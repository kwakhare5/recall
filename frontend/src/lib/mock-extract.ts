import type { Fact, ProposedFact } from "./types";

export const SAMPLE_PASTE_TEXT =
  "Deploy sync with @maya and @dev, 24 dec. Rollback script merged this morning, so Friday schema deploys are unblocked again. Also keep Redis session TTL at 7 days. Support wants webhook retries bumped to 5 attempts with exponential backoff.";

export function extractMockProposals(
  rawText: string,
  cardId: string,
  existingFacts: Fact[]
): ProposedFact[] {
  const existingFreeze = existingFacts.find(
    (f) => f.cardId === cardId && f.status === "live" && f.claim.toLowerCase().includes("freeze")
  );

  if (rawText.toLowerCase().includes("unblocked")) {
    return [
      {
        id: `prop-${Date.now()}-1`,
        claim: "Friday schema deploys are unblocked after rollback script merged",
        lane: "deploy",
        author: "@maya",
        dateLabel: "24 dec",
        sourceLabel: "pasted note",
        evidenceQuote:
          "Rollback script merged this morning, so Friday schema deploys are unblocked again.",
        judgment: existingFreeze ? "kill" : "unrelated",
        targetFactId: existingFreeze?.id,
        targetClaim: existingFreeze?.claim,
        targetDateLabel: existingFreeze?.dateLabel,
        accepted: true,
        keepBoth: false,
      },
      {
        id: `prop-${Date.now()}-2`,
        claim: "Redis session TTL stays at 7 days",
        lane: "auth",
        author: "@maya",
        dateLabel: "24 dec",
        sourceLabel: "pasted note",
        evidenceQuote: "Also keep Redis session TTL at 7 days.",
        judgment: "unrelated",
        accepted: true,
        keepBoth: false,
      },
      {
        id: `prop-${Date.now()}-3`,
        claim: "webhook retries bumped to 5 attempts with exponential backoff",
        lane: "webhooks",
        author: "@dev",
        dateLabel: "24 dec",
        sourceLabel: "pasted note",
        evidenceQuote:
          "Support wants webhook retries bumped to 5 attempts with exponential backoff.",
        judgment: "unrelated",
        accepted: true,
        keepBoth: false,
      },
    ];
  }

  const sentences = rawText
    .split(/[.!?]\s+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 15)
    .slice(0, 4);

  return sentences.map((sentence, idx) => ({
    id: `prop-${Date.now()}-${idx}`,
    claim: sentence.charAt(0).toLowerCase() + sentence.slice(1).replace(/\.$/, ""),
    lane: idx === 0 ? "general" : "notes",
    author: "you",
    dateLabel: "today",
    sourceLabel: "pasted note",
    evidenceQuote: sentence.endsWith(".") ? sentence : `${sentence}.`,
    judgment: "unrelated",
    accepted: true,
    keepBoth: false,
  }));
}
