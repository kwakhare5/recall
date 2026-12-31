"use client";

import { useId, useMemo, useState } from "react";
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
  if (maxTime <= minTime) return 45;
  const raw = ((t - minTime) / (maxTime - minTime)) * 100;
  return Math.max(4, Math.min(78, raw));
}

function computePositions(
  facts: Fact[],
  minTime: number,
  maxTime: number
): Map<string, number> {
  const positions = new Map<string, number>();
  const buckets = new Map<string, Fact[]>();
  for (const fact of facts) {
    const list = buckets.get(fact.date) ?? [];
    list.push(fact);
    buckets.set(fact.date, list);
  }
  for (const [isoDate, group] of buckets.entries()) {
    const base = dateToPercent(isoDate, minTime, maxTime);
    if (group.length === 1) {
      positions.set(group[0].id, base);
      continue;
    }
    const spread = 8;
    const startOffset = -((group.length - 1) * spread) / 2;
    group.forEach((fact, idx) => {
      const shifted = Math.max(4, Math.min(78, base + startOffset + idx * spread));
      positions.set(fact.id, shifted);
    });
  }
  return positions;
}

export function LineageView({ facts, sources, onSelectFact }: LineageViewProps) {
  const rawInstanceId = useId();
  const instanceId = rawInstanceId.replace(/[^a-zA-Z0-9_-]/g, "");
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
          const dimmed = hoveredLane !== null && hoveredLane !== lane;
          const conflicts = laneFacts.filter((f) => f.status === "conflict");
          const nonConflicts = laneFacts.filter((f) => f.status !== "conflict");
          const factById = new Map(laneFacts.map((f) => [f.id, f]));
          const positions = computePositions(nonConflicts, minTime, maxTime);

          const killLinks = nonConflicts
            .filter((f) => f.status === "dead" && f.killedByFactId && factById.has(f.killedByFactId))
            .map((deadFact, idx) => ({
              key: `${deadFact.id}-${deadFact.killedByFactId}`,
              markerId: `arrow-${instanceId}-${laneIndex}-${idx}`,
              startX: positions.get(deadFact.id) ?? dateToPercent(deadFact.date, minTime, maxTime),
              endX:
                positions.get(deadFact.killedByFactId!) ??
                dateToPercent(factById.get(deadFact.killedByFactId!)!.date, minTime, maxTime),
              curveDepth: 22 + (idx % 3) * 8,
            }));

          const hasFork = conflicts.length >= 2;
          const forkX = hasFork
            ? Math.min(68, dateToPercent(conflicts[conflicts.length - 1].date, minTime, maxTime))
            : 0;
          const conflictHeight = hasFork ? Math.max(112, conflicts.length * 56) : 0;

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

              <div className="relative flex-1 min-h-[104px] space-y-2">
                {nonConflicts.length > 0 && (
                  <div className="relative min-h-[104px]">
                    <div className="absolute left-0 right-0 top-[56px] h-[1px] bg-line-subtle" />

                    {killLinks.length > 0 && (
                      <svg
                        className="absolute left-0 right-0 top-[56px] w-full h-12 overflow-visible pointer-events-none"
                        viewBox="0 0 100 40"
                        preserveAspectRatio="none"
                      >
                        {killLinks.map((link) => (
                          <g key={link.key}>
                            <path
                              d={`M ${link.startX} 0 Q ${(link.startX + link.endX) / 2} ${link.curveDepth} ${link.endX} 2`}
                              fill="none"
                              stroke="#bdb8ac"
                              strokeWidth="1.25"
                              vectorEffect="non-scaling-stroke"
                            />
                            <circle cx={link.endX} cy="2" r="1.4" fill="#bdb8ac" vectorEffect="non-scaling-stroke" />
                          </g>
                        ))}
                      </svg>
                    )}

                    {nonConflicts.map((fact) => {
                      const x = positions.get(fact.id) ?? dateToPercent(fact.date, minTime, maxTime);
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
                    })}
                  </div>
                )}

                {hasFork && (
                  <div className="relative" style={{ height: `${conflictHeight}px` }}>
                    <div
                      className="absolute left-0 right-0 h-[1px] bg-line-subtle"
                      style={{ top: `${conflictHeight / 2}px` }}
                    />
                    <span
                      className="absolute -translate-x-full -translate-y-1/2 pr-2 pointer-events-none"
                      style={{ left: `${forkX}%`, top: `${conflictHeight / 2 - 18}px` }}
                    >
                      <span className="inline-block px-2 py-0.5 rounded-[6px] bg-amber-bg text-amber-text text-[11.5px] font-medium whitespace-nowrap">
                        needs you
                      </span>
                    </span>

                    <span
                      className="absolute -translate-x-1/2 -translate-y-1/2 w-[5px] h-[5px] rounded-full bg-amber-line"
                      style={{ left: `${forkX}%`, top: `${conflictHeight / 2}px` }}
                    />

                    <svg
                      className="absolute inset-0 w-full h-full pointer-events-none overflow-visible"
                      viewBox={`0 0 100 ${conflictHeight}`}
                      preserveAspectRatio="none"
                    >
                      {conflicts.map((cf, i) => {
                        const targetY = ((i + 0.5) * conflictHeight) / conflicts.length;
                        return (
                          <path
                            key={cf.id}
                            d={`M ${forkX} ${conflictHeight / 2} Q ${forkX + 4} ${targetY} ${forkX + 7} ${targetY}`}
                            fill="none"
                            stroke="#c79a3f"
                            strokeWidth="1.25"
                            vectorEffect="non-scaling-stroke"
                          />
                        );
                      })}
                    </svg>

                    {conflicts.map((cf, i) => {
                      const targetY = ((i + 0.5) * conflictHeight) / conflicts.length;
                      return (
                        <button
                          key={cf.id}
                          type="button"
                          onClick={() => onSelectFact(cf)}
                          className="absolute text-left cursor-pointer group flex items-start gap-2.5 max-w-[240px] -translate-y-1/2"
                          style={{ left: `${forkX + 7}%`, top: `${targetY}px` }}
                        >
                          <span className="mt-[4px] -ml-1 w-2 h-2 rounded-full bg-ink shrink-0 ring-4 ring-surface group-hover:scale-125 transition-transform" />
                          <span className="min-w-0">
                            <span className="block text-[13.5px] font-medium leading-[1.3] text-ink group-hover:underline">
                              {cf.claim}
                            </span>
                            <span className="block text-[12px] text-ink-muted mt-0.5">
                              {getSourceShort(cf)}
                            </span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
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
          ? "conflicting live claims are kept visible until you pick one."
          : "every dot opens the original message with the highlighted sentence."}
      </p>
    </div>
  );
}
