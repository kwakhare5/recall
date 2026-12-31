"use client";

import { useMemo, useState } from "react";
import type { Fact, Source } from "@/lib/types";
import { sourceShortLabel } from "@/components/brand/source-icon";

interface LineageViewProps {
  facts: Fact[];
  sources: Source[];
  onSelectFact: (fact: Fact) => void;
}

const MONTH_LABELS = [
  "jan",
  "feb",
  "mar",
  "apr",
  "may",
  "jun",
  "jul",
  "aug",
  "sep",
  "oct",
  "nov",
  "dec",
];

function buildAxisTicks(minTime: number, maxTime: number): string[] {
  const start = new Date(minTime);
  const end = new Date(maxTime);
  const totalSpan = Math.max(1, maxTime - minTime);
  const tickCount = 4;
  const ticks: string[] = [];
  for (let i = 0; i < tickCount; i += 1) {
    const t = new Date(start.getTime() + (totalSpan * i) / (tickCount - 1));
    const label =
      start.getUTCFullYear() === end.getUTCFullYear()
        ? MONTH_LABELS[t.getUTCMonth()]
        : `${MONTH_LABELS[t.getUTCMonth()]} ${String(t.getUTCFullYear()).slice(-2)}`;
    if (ticks[ticks.length - 1] !== label) ticks.push(label);
  }
  return ticks;
}

function dateToPercent(isoDate: string, minTime: number, maxTime: number): number {
  const t = new Date(isoDate).getTime();
  if (maxTime <= minTime) return 50;
  const raw = ((t - minTime) / (maxTime - minTime)) * 100;
  return Math.max(4, Math.min(82, raw));
}

export function LineageView({ facts, sources, onSelectFact }: LineageViewProps) {
  const [hoveredLane, setHoveredLane] = useState<string | null>(null);

  const sourceMap = useMemo(() => new Map(sources.map((s) => [s.id, s])), [sources]);

  const { lanes, minTime, maxTime, axisTicks, hasConflict } = useMemo(() => {
    const grouped = new Map<string, Fact[]>();
    let min = Infinity;
    let max = -Infinity;
    let conflict = false;

    for (const fact of facts) {
      const t = new Date(fact.date).getTime();
      if (Number.isFinite(t)) {
        if (t < min) min = t;
        if (t > max) max = t;
      }
      if (fact.status === "conflict") conflict = true;

      const list = grouped.get(fact.lane) ?? [];
      list.push(fact);
      grouped.set(fact.lane, list);
    }

    const hasDates = Number.isFinite(min) && Number.isFinite(max);
    if (!hasDates) {
      min = 0;
      max = 0;
    } else {
      const DAY_MS = 24 * 60 * 60 * 1000;
      if (max - min < 15 * DAY_MS) {
        min -= 15 * DAY_MS;
        max += 15 * DAY_MS;
      }
    }

    const sortedLanes = Array.from(grouped.entries()).map(([lane, items]) => ({
      lane,
      facts: [...items].sort((a, b) => new Date(a.date).getTime() - new Date(b.date).getTime()),
    }));

    return {
      lanes: sortedLanes,
      minTime: min,
      maxTime: max,
      axisTicks: hasDates ? buildAxisTicks(min, max) : [],
      hasConflict: conflict,
    };
  }, [facts]);

  const getSourceShort = (fact: Fact) => {
    const src = sourceMap.get(fact.sourceId);
    if (!src) return fact.dateLabel;
    return `${sourceShortLabel(src.kind)} · ${fact.dateLabel}`;
  };

  return (
    <div className="pt-2">
      <div className="space-y-6">
        {lanes.map(({ lane, facts: laneFacts }, laneIndex) => {
          const arrowId = `arrow-${laneIndex}`;
          const dimmed = hoveredLane !== null && hoveredLane !== lane;
          const conflicts = laneFacts.filter((f) => f.status === "conflict");
          const nonConflicts = laneFacts.filter((f) => f.status !== "conflict");
          const deadFact = nonConflicts.find((f) => f.status === "dead" && f.killedByFactId);
          const killerFact = deadFact
            ? nonConflicts.find((f) => f.id === deadFact.killedByFactId)
            : undefined;

          const startX = deadFact ? dateToPercent(deadFact.date, minTime, maxTime) : 0;
          const endX = killerFact ? dateToPercent(killerFact.date, minTime, maxTime) : 0;
          const forkX =
            conflicts.length >= 2
              ? Math.min(72, dateToPercent(conflicts[conflicts.length - 1].date, minTime, maxTime))
              : 0;

          return (
            <div
              key={lane}
              onMouseEnter={() => setHoveredLane(lane)}
              onMouseLeave={() => setHoveredLane(null)}
              className={`flex items-start gap-4 transition-opacity duration-150 ${
                dimmed ? "opacity-40" : "opacity-100"
              }`}
            >
              <div className="w-[88px] shrink-0 pt-[48px] text-[12px] font-medium text-ink-muted tracking-[0.01em] truncate">
                {lane}
              </div>

              <div className="relative flex-1 min-h-[104px]">
                <div className="absolute left-0 right-0 top-[56px] h-[1px] bg-line-subtle" />

                {deadFact && killerFact && (
                  <svg
                    className="absolute left-0 right-0 top-[56px] w-full h-10 overflow-visible pointer-events-none"
                    viewBox="0 0 100 32"
                    preserveAspectRatio="none"
                  >
                    <defs>
                      <marker
                        id={arrowId}
                        markerWidth="5"
                        markerHeight="5"
                        refX="4"
                        refY="2.5"
                        orient="auto"
                      >
                        <path d="M0,0 L5,2.5 L0,5" fill="none" stroke="#bdb8ac" strokeWidth="1" />
                      </marker>
                    </defs>
                    <path
                      d={`M ${startX} 0 Q ${(startX + endX) / 2} 26 ${endX - 0.8} 2`}
                      fill="none"
                      stroke="#bdb8ac"
                      strokeWidth="0.4"
                      markerEnd={`url(#${arrowId})`}
                    />
                  </svg>
                )}

                {conflicts.length >= 2 ? (
                  <div className="relative h-[112px]">
                    <span
                      className="absolute top-[28px] -translate-x-full pr-2 pointer-events-none"
                      style={{ left: `${forkX}%` }}
                    >
                      <span className="inline-block px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text text-[11.5px] font-medium whitespace-nowrap">
                        needs you
                      </span>
                    </span>

                    <span
                      className="absolute top-[53.5px] -translate-x-1/2 w-[5px] h-[5px] rounded-full bg-amber-line"
                      style={{ left: `${forkX}%` }}
                    />

                    <svg
                      className="absolute inset-0 w-full h-full pointer-events-none overflow-visible"
                      viewBox="0 0 100 112"
                      preserveAspectRatio="none"
                    >
                      <path
                        d={`M ${forkX} 56 Q ${forkX + 4} 28 ${forkX + 7} 26`}
                        fill="none"
                        stroke="#c79a3f"
                        strokeWidth="1.25"
                        vectorEffect="non-scaling-stroke"
                      />
                      <path
                        d={`M ${forkX} 56 Q ${forkX + 4} 84 ${forkX + 7} 86`}
                        fill="none"
                        stroke="#c79a3f"
                        strokeWidth="1.25"
                        vectorEffect="non-scaling-stroke"
                      />
                    </svg>

                    {conflicts.slice(0, 2).map((cf, i) => (
                      <button
                        key={cf.id}
                        type="button"
                        onClick={() => onSelectFact(cf)}
                        className="absolute text-left cursor-pointer group flex items-start gap-2.5 max-w-[230px]"
                        style={{ left: `${forkX + 7}%`, top: `${i === 0 ? 22 : 82}px` }}
                      >
                        <span className="mt-[2px] -ml-1 w-2 h-2 rounded-full bg-ink shrink-0 ring-4 ring-surface group-hover:scale-125 transition-transform" />
                        <span className="min-w-0 -mt-2">
                          <span className="block text-[13.5px] font-medium leading-[1.3] text-ink group-hover:underline">
                            {cf.claim}
                          </span>
                          <span className="block text-[12px] text-ink-muted mt-0.5">
                            {getSourceShort(cf)}
                          </span>
                        </span>
                      </button>
                    ))}
                  </div>
                ) : (
                  nonConflicts.map((fact) => {
                    const x = dateToPercent(fact.date, minTime, maxTime);
                    const isDead = fact.status === "dead";
                    return (
                      <div key={fact.id} className="absolute top-0" style={{ left: `${x}%` }}>
                        <button
                          type="button"
                          onClick={() => onSelectFact(fact)}
                          className="group text-left cursor-pointer flex flex-col items-start -ml-1"
                        >
                          <span className="mb-3 max-w-[210px] pl-1">
                            <span
                              className={`block text-[13.5px] leading-[1.3] ${
                                isDead
                                  ? "text-ink-muted line-through font-normal"
                                  : "text-ink font-medium group-hover:underline"
                              }`}
                            >
                              {fact.claim}
                            </span>
                            <span className="block text-[12px] text-ink-muted mt-0.5">
                              {getSourceShort(fact)}
                            </span>
                          </span>
                          <span
                            className={`w-2 h-2 rounded-full transition-transform group-hover:scale-125 ${
                              isDead
                                ? "bg-surface border-[1.5px] border-line-inactive"
                                : "bg-ink"
                            }`}
                          />
                        </button>
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          );
        })}
      </div>

      <div className="mt-6 pl-[104px]">
        <div className="border-t border-line-subtle pt-2.5 flex justify-between text-[11.5px] text-ink-muted">
          {axisTicks.map((m) => (
            <span key={m}>{m}</span>
          ))}
        </div>
      </div>

      <p className="mt-6 text-center text-[12.5px] text-ink-muted">
        {hasConflict
          ? "two live claims disagree. both are kept until you pick one."
          : "every dot opens the original message with the highlighted sentence."}
      </p>
    </div>
  );
}
