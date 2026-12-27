from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from eval.schemas import (
    RESULTS_DIR,
    AnswerKey,
    GoldFact,
    PredictedFact,
    ThreadPrediction,
)

ClaimMatcher = Callable[[str, str], bool]
EmbedTextFn = Callable[[str], list[float]]

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is",
    "it", "of", "on", "or", "that", "the", "this", "to", "use", "uses", "with",
}


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if w not in _STOPWORDS and len(w) > 1}


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def make_embedding_matcher(
    embed_fn: EmbedTextFn,
    *,
    min_similarity: float = 0.78,
) -> ClaimMatcher:
    """Build a cached semantic claim matcher using cosine similarity of embeddings."""
    cache: dict[str, list[float]] = {}

    def _embed_cached(text: str) -> list[float]:
        key = text.strip()
        if key not in cache:
            cache[key] = embed_fn(key)
        return cache[key]

    def _match(gold_claim: str, pred_claim: str) -> bool:
        g = gold_claim.strip()
        p = pred_claim.strip()
        if not g or not p:
            return g.lower() == p.lower()
        if g.lower() == p.lower():
            return True
        return _cosine_similarity(_embed_cached(g), _embed_cached(p)) >= min_similarity

    return _match


def token_overlap_matcher(gold_claim: str, pred_claim: str, *, min_jaccard: float = 0.5) -> bool:
    """Deterministic fallback claim matcher based on normalized content-token Jaccard overlap."""
    g = _content_tokens(gold_claim)
    p = _content_tokens(pred_claim)
    if not g or not p:
        return gold_claim.strip().lower() == pred_claim.strip().lower()
    overlap = len(g & p)
    union = len(g | p)
    return (overlap / union) >= min_jaccard


@dataclass(frozen=True)
class FailureRecord:
    setup: str
    slug: str
    kind: str  # wrong_kill | missed_live | missed_conflict | unverified_evidence
    gold_claim: str
    predicted_claim: str | None
    source_message_id: str
    detail: str


@dataclass
class SetupScore:
    setup: str
    threads_scored: int = 0
    threads_skipped: int = 0
    gold_live_total: int = 0
    live_facts_kept: int = 0
    live_facts_wrongly_killed: int = 0
    gold_conflict_groups: int = 0
    conflicts_caught: int = 0
    predicted_total: int = 0
    unverified_evidence_count: int = 0
    total_latency_s: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    failures: list[FailureRecord] = field(default_factory=list)

    @property
    def live_kept_rate(self) -> float:
        return (self.live_facts_kept / self.gold_live_total) if self.gold_live_total else 0.0

    @property
    def wrong_kill_rate(self) -> float:
        return (self.live_facts_wrongly_killed / self.gold_live_total) if self.gold_live_total else 0.0

    @property
    def conflict_catch_rate(self) -> float:
        return (self.conflicts_caught / self.gold_conflict_groups) if self.gold_conflict_groups else 0.0

    @property
    def unverified_evidence_rate(self) -> float:
        return (self.unverified_evidence_count / self.predicted_total) if self.predicted_total else 0.0

    @property
    def avg_latency_s(self) -> float:
        return (self.total_latency_s / self.threads_scored) if self.threads_scored else 0.0


def match_predictions_to_gold(
    gold_facts: list[GoldFact],
    predicted_facts: list[PredictedFact],
    *,
    matcher: ClaimMatcher = token_overlap_matcher,
) -> dict[str, PredictedFact | None]:
    """Match each gold fact to at most one predicted fact sharing the same source_message_id."""
    by_msg: dict[str, list[PredictedFact]] = defaultdict(list)
    for pred in predicted_facts:
        by_msg[pred.source_message_id].append(pred)

    used_pred_ids: set[str] = set()
    matches: dict[str, PredictedFact | None] = {}
    for gold in gold_facts:
        matched: PredictedFact | None = None
        for candidate in by_msg.get(gold.source_message_id, []):
            if candidate.id in used_pred_ids:
                continue
            if matcher(gold.claim, candidate.claim):
                matched = candidate
                used_pred_ids.add(candidate.id)
                break
        matches[gold.id] = matched
    return matches


def score_setup(
    setup: str,
    answer_keys: list[AnswerKey],
    predictions: list[ThreadPrediction],
    *,
    matcher: ClaimMatcher = token_overlap_matcher,
) -> SetupScore:
    """Compute headline metrics and per-failure records for one eval setup."""
    preds_by_slug = {p.slug: p for p in predictions if p.setup == setup}
    score = SetupScore(setup=setup)

    for key in answer_keys:
        pred = preds_by_slug.get(key.slug)
        if pred is None or pred.error:
            score.threads_skipped += 1
            continue

        score.threads_scored += 1
        score.total_latency_s += pred.latency_s
        score.total_prompt_tokens += pred.prompt_tokens
        score.total_completion_tokens += pred.completion_tokens
        score.predicted_total += len(pred.facts)

        for pf in pred.facts:
            if not pf.evidence_verified:
                score.unverified_evidence_count += 1
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="unverified_evidence",
                        gold_claim="",
                        predicted_claim=pf.claim,
                        source_message_id=pf.source_message_id,
                        detail=f"Evidence quote could not be verified verbatim: {pf.evidence_quote!r}",
                    )
                )

        matches = match_predictions_to_gold(key.facts, pred.facts, matcher=matcher)

        for gold in key.facts:
            if gold.status != "live":
                continue
            score.gold_live_total += 1
            matched = matches.get(gold.id)
            if matched is None:
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="missed_live",
                        gold_claim=gold.claim,
                        predicted_claim=None,
                        source_message_id=gold.source_message_id,
                        detail="No matching predicted fact found for gold live fact.",
                    )
                )
            elif matched.status == "dead":
                score.live_facts_wrongly_killed += 1
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="wrong_kill",
                        gold_claim=gold.claim,
                        predicted_claim=matched.claim,
                        source_message_id=gold.source_message_id,
                        detail=f"Gold live fact was wrongly killed. Reason: {matched.judgment_reason or 'n/a'}",
                    )
                )
            else:
                score.live_facts_kept += 1

        conflict_groups: dict[str, list[GoldFact]] = defaultdict(list)
        for gold in key.facts:
            if gold.status == "conflict" and gold.conflict_group_id:
                conflict_groups[gold.conflict_group_id].append(gold)

        for group_id, group_facts in conflict_groups.items():
            score.gold_conflict_groups += 1
            matched_group = [matches.get(g.id) for g in group_facts]
            all_present = all(m is not None for m in matched_group)
            none_killed = all(m is not None and m.status != "dead" for m in matched_group)
            if all_present and none_killed:
                score.conflicts_caught += 1
            else:
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="missed_conflict",
                        gold_claim=" | ".join(g.claim for g in group_facts),
                        predicted_claim=" | ".join(m.claim if m else "<missing>" for m in matched_group),
                        source_message_id=", ".join(g.source_message_id for g in group_facts),
                        detail=f"Conflict group '{group_id}' was not preserved (missing side or wrongly killed).",
                    )
                )

    return score


def format_summary_markdown(scores: list[SetupScore]) -> str:
    """Render a side-by-side comparison table across setups."""
    lines = [
        "# Eval Summary",
        "",
        "| Setup | Scored | Live kept | Wrongly killed | Conflicts caught | Unverified evidence | Avg latency (s) | Tokens (in / out) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in scores:
        lines.append(
            f"| {s.setup} | {s.threads_scored} "
            f"| {s.live_facts_kept}/{s.gold_live_total} ({s.live_kept_rate:.0%}) "
            f"| {s.live_facts_wrongly_killed}/{s.gold_live_total} ({s.wrong_kill_rate:.0%}) "
            f"| {s.conflicts_caught}/{s.gold_conflict_groups} ({s.conflict_catch_rate:.0%}) "
            f"| {s.unverified_evidence_count}/{s.predicted_total} ({s.unverified_evidence_rate:.0%}) "
            f"| {s.avg_latency_s:.2f} | {s.total_prompt_tokens} / {s.total_completion_tokens} |"
        )
    lines.append("")
    return "\n".join(lines)


def format_failures_markdown(scores: list[SetupScore]) -> str:
    """Render a human-readable failure log across all setups."""
    lines = ["# Eval Failure Log", ""]
    any_failure = False
    for s in scores:
        if not s.failures:
            continue
        any_failure = True
        lines.append(f"## {s.setup} ({len(s.failures)} issue(s))")
        lines.append("")
        for f in s.failures:
            lines.append(f"- **[{f.kind}]** `{f.slug}` (`{f.source_message_id}`)")
            if f.gold_claim:
                lines.append(f"  - gold: {f.gold_claim}")
            if f.predicted_claim is not None:
                lines.append(f"  - pred: {f.predicted_claim}")
            lines.append(f"  - detail: {f.detail}")
        lines.append("")
    if not any_failure:
        lines.append("No failures recorded.")
        lines.append("")
    return "\n".join(lines)


def write_reports(
    scores: list[SetupScore],
    *,
    run_id: str,
    results_dir: Path = RESULTS_DIR,
) -> tuple[Path, Path]:
    """Write summary.md and failures.md under eval/results/<run_id>/."""
    run_dir = results_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    summary_path = run_dir / "summary.md"
    failures_path = run_dir / "failures.md"
    summary_path.write_text(format_summary_markdown(scores), encoding="utf-8")
    failures_path.write_text(format_failures_markdown(scores), encoding="utf-8")
    return summary_path, failures_path
