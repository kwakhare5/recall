"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { INITIAL_CARDS, INITIAL_FACTS, INITIAL_SOURCES } from "@/lib/mock-data";
import { resolveConflictFacts } from "@/lib/fact-actions";
import type { Fact } from "@/lib/types";
import { CardView } from "@/components/card/card-view";
import { SourceProofView } from "@/components/proof/source-proof-view";

export function LandingCardPreview() {
  const router = useRouter();
  const card = INITIAL_CARDS[0];
  const [facts, setFacts] = useState<Fact[]>(() =>
    INITIAL_FACTS.filter((f) => f.cardId === card.id)
  );
  const sources = INITIAL_SOURCES.filter((s) => s.cardId === card.id);

  return (
    <div className="w-full text-left">
      <CardView
        card={card}
        facts={facts}
        sources={sources}
        onOpenSource={(fact) => router.push(`/app?card=${card.id}&fact=${fact.id}`)}
        onOpenTimeline={(fact) =>
          router.push(`/app?card=${card.id}&fact=${fact.id}&view=timeline`)
        }
        onResolveConflict={(winnerId, conflictGroupId) =>
          setFacts((prev) => resolveConflictFacts(prev, winnerId, conflictGroupId))
        }
      />
    </div>
  );
}

export function LandingSourcePreview() {
  const router = useRouter();
  const card = INITIAL_CARDS[0];
  const fact = INITIAL_FACTS.find((f) => f.id === "fact-ag-cookie")!;
  const source = INITIAL_SOURCES.find((s) => s.id === fact.sourceId)!;
  const replaced = INITIAL_FACTS.find((f) => f.id === fact.replacesFactId);

  return (
    <div className="w-full text-left">
      <SourceProofView
        card={card}
        fact={fact}
        source={source}
        replacedFact={replaced}
        onBack={() => router.push(`/app?card=${card.id}`)}
      />
    </div>
  );
}
