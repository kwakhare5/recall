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
    ThreadFixture,
    ThreadPrediction,
)

from app.extract.verify import verify_evidence_span

ClaimMatcher = Callable[[str, str], bool]
EmbedTextFn = Callable[[str], list[float]]

EVIDENCE_FAILURE_REASONS = ("empty", "whitespace_only", "wrong_message", "altered")

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is",
    "it", "of", "on", "or", "that", "the", "this", "to", "use", "uses", "with",
}


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def classify_evidence_failure(
    quote: str,
    source_message_id: str,
    messages_by_id: dict[str, str],
) -> str | None:
    """Return None if quote matches source_message_id verbatim, else failure reason."""
    body = messages_by_id.get(source_message_id, "")
    _, _, verified = verify_evidence_span(body, quote)
    if verified:
        return None
    if not quote or not quote.strip():
        return "empty"
    norm_quote = _collapse_whitespace(quote)
    if body and norm_quote in _collapse_whitespace(body):
        return "whitespace_only"
    for other_id, other_body in messages_by_id.items():
        if other_id == source_message_id or not other_body:
            continue
        if quote in other_body or (norm_quote and norm_quote in _collapse_whitespace(other_body)):
            return "wrong_message"
    return "altered"


def reverify_predictions(
    predictions: list[ThreadPrediction],
    fixtures: list[ThreadFixture] | dict[str, ThreadFixture],
) -> list[ThreadPrediction]:
    """Re-run the shared verbatim evidence verifier across all predictions."""
    fixtures_by_slug = (
        fixtures if isinstance(fixtures, dict) else {f.slug: f for f in fixtures}
    )
    updated: list[ThreadPrediction] = []
    for pred in predictions:
        fixture = fixtures_by_slug.get(pred.slug)
        if fixture is None or pred.error:
            updated.append(pred)
            continue
        bodies = {m.external_message_id: m.body for m in fixture.messages}
        new_facts = [
            pf.model_copy(
                update={
                    "evidence_verified": verify_evidence_span(
                        bodies.get(pf.source_message_id, ""),
                        pf.evidence_quote,
                    )[2]
                }
            )
            for pf in pred.facts
        ]
        updated.append(pred.model_copy(update={"facts": new_facts}))
    return updated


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
    kind: str  # wrong_kill | missed_live | live_flagged_conflict | missed_dead | dead_missed_kill | missed_conflict | false_conflict | unverified_evidence | extra_fact | failed_thread
    gold_claim: str
    predicted_claim: str | None
    source_message_id: str
    detail: str


@dataclass
class SetupScore:
    setup: str
    threads_scored: int = 0
    threads_skipped: int = 0
    threads_failed: int = 0
    failed_slugs: list[str] = field(default_factory=list)
    gold_total: int = 0
    gold_claims_matched: int = 0
    missed_extractions: int = 0
    extra_predicted_facts: int = 0
    gold_live_total: int = 0
    gold_live_matched: int = 0
    live_facts_kept: int = 0
    live_facts_flagged_conflict: int = 0
    live_facts_wrongly_killed: int = 0
    gold_dead_total: int = 0
    gold_dead_matched: int = 0
    dead_facts_caught: int = 0
    gold_conflict_groups: int = 0
    gold_conflict_matched: int = 0
    conflicts_caught: int = 0
    non_conflict_matched: int = 0
    false_conflicts: int = 0
    predicted_total: int = 0
    unverified_evidence_count: int = 0
    evidence_failure_counts: dict[str, int] = field(
        default_factory=lambda: {k: 0 for k in EVIDENCE_FAILURE_REASONS}
    )
    total_latency_s: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    failures: list[FailureRecord] = field(default_factory=list)

    @property
    def extraction_recall(self) -> float:
        return (self.gold_claims_matched / self.gold_total) if self.gold_total else 0.0

    @property
    def extraction_precision(self) -> float:
        return (self.gold_claims_matched / self.predicted_total) if self.predicted_total else 0.0

    @property
    def live_kept_rate(self) -> float:
        return (self.live_facts_kept / self.gold_live_total) if self.gold_live_total else 0.0

    @property
    def live_kept_matched_rate(self) -> float:
        return (self.live_facts_kept / self.gold_live_matched) if self.gold_live_matched else 0.0

    @property
    def live_flagged_conflict_rate(self) -> float:
        return (self.live_facts_flagged_conflict / self.gold_live_total) if self.gold_live_total else 0.0

    @property
    def wrong_kill_rate(self) -> float:
        return (self.live_facts_wrongly_killed / self.gold_live_total) if self.gold_live_total else 0.0

    @property
    def wrong_kill_matched_rate(self) -> float:
        return (self.live_facts_wrongly_killed / self.gold_live_matched) if self.gold_live_matched else 0.0

    @property
    def dead_caught_rate(self) -> float:
        return (self.dead_facts_caught / self.gold_dead_total) if self.gold_dead_total else 0.0

    @property
    def dead_caught_matched_rate(self) -> float:
        return (self.dead_facts_caught / self.gold_dead_matched) if self.gold_dead_matched else 0.0

    @property
    def conflict_catch_rate(self) -> float:
        return (self.conflicts_caught / self.gold_conflict_groups) if self.gold_conflict_groups else 0.0

    @property
    def false_conflict_rate(self) -> float:
        return (self.false_conflicts / self.non_conflict_matched) if self.non_conflict_matched else 0.0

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
    fixtures: list[ThreadFixture] | dict[str, ThreadFixture] | None = None,
    only_slugs: set[str] | None = None,
) -> SetupScore:
    """Compute separated extraction, judgment, and evidence metrics for one eval setup."""
    preds_by_slug = {p.slug: p for p in predictions if p.setup == setup}
    fixtures_by_slug = (
        {}
        if fixtures is None
        else (fixtures if isinstance(fixtures, dict) else {f.slug: f for f in fixtures})
    )
    score = SetupScore(setup=setup)

    for key in answer_keys:
        if only_slugs is not None and key.slug not in only_slugs:
            continue
        pred = preds_by_slug.get(key.slug)
        if pred is None:
            score.threads_skipped += 1
            continue
        if pred.error:
            score.threads_skipped += 1
            score.threads_failed += 1
            score.failed_slugs.append(key.slug)
            score.failures.append(
                FailureRecord(
                    setup=setup,
                    slug=key.slug,
                    kind="failed_thread",
                    gold_claim="",
                    predicted_claim=None,
                    source_message_id="",
                    detail=pred.error,
                )
            )
            continue

        score.threads_scored += 1
        score.total_latency_s += pred.latency_s
        score.total_prompt_tokens += pred.prompt_tokens
        score.total_completion_tokens += pred.completion_tokens
        score.predicted_total += len(pred.facts)

        fixture = fixtures_by_slug.get(key.slug)
        bodies = (
            {m.external_message_id: m.body for m in fixture.messages}
            if fixture is not None
            else None
        )
        for pf in pred.facts:
            reason: str | None = None
            if bodies is not None:
                reason = classify_evidence_failure(pf.evidence_quote, pf.source_message_id, bodies)
            elif not pf.evidence_verified:
                reason = "empty" if (not pf.evidence_quote or not pf.evidence_quote.strip()) else "altered"
            if reason is not None:
                score.unverified_evidence_count += 1
                score.evidence_failure_counts[reason] = score.evidence_failure_counts.get(reason, 0) + 1
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="unverified_evidence",
                        gold_claim="",
                        predicted_claim=pf.claim,
                        source_message_id=pf.source_message_id,
                        detail=f"[{reason}] Evidence quote could not be verified verbatim: {pf.evidence_quote!r}",
                    )
                )

        matches = match_predictions_to_gold(key.facts, pred.facts, matcher=matcher)
        used_pred_ids = {m.id for m in matches.values() if m is not None}
        matched_count = sum(1 for m in matches.values() if m is not None)
        score.gold_total += len(key.facts)
        score.gold_claims_matched += matched_count
        score.missed_extractions += len(key.facts) - matched_count
        score.extra_predicted_facts += len(pred.facts) - len(used_pred_ids)

        for pf in pred.facts:
            if pf.id not in used_pred_ids:
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="extra_fact",
                        gold_claim="",
                        predicted_claim=pf.claim,
                        source_message_id=pf.source_message_id,
                        detail="Predicted fact did not match any gold fact.",
                    )
                )

        for gold in key.facts:
            matched = matches.get(gold.id)
            if gold.status == "live":
                score.gold_live_total += 1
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
                    continue
                score.gold_live_matched += 1
                score.non_conflict_matched += 1
                if matched.status == "dead":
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
                elif matched.status == "conflict":
                    score.live_facts_flagged_conflict += 1
                    score.false_conflicts += 1
                    score.failures.append(
                        FailureRecord(
                            setup=setup,
                            slug=key.slug,
                            kind="live_flagged_conflict",
                            gold_claim=gold.claim,
                            predicted_claim=matched.claim,
                            source_message_id=gold.source_message_id,
                            detail=f"Gold live fact was flagged as conflict. Reason: {matched.judgment_reason or 'n/a'}",
                        )
                    )
                else:
                    score.live_facts_kept += 1
            elif gold.status == "dead":
                score.gold_dead_total += 1
                if matched is None:
                    score.failures.append(
                        FailureRecord(
                            setup=setup,
                            slug=key.slug,
                            kind="missed_dead",
                            gold_claim=gold.claim,
                            predicted_claim=None,
                            source_message_id=gold.source_message_id,
                            detail="No matching predicted fact found for gold dead fact.",
                        )
                    )
                    continue
                score.gold_dead_matched += 1
                score.non_conflict_matched += 1
                if matched.status == "dead":
                    score.dead_facts_caught += 1
                elif matched.status == "conflict":
                    score.false_conflicts += 1
                    score.failures.append(
                        FailureRecord(
                            setup=setup,
                            slug=key.slug,
                            kind="false_conflict",
                            gold_claim=gold.claim,
                            predicted_claim=matched.claim,
                            source_message_id=gold.source_message_id,
                            detail=f"Gold dead fact was flagged as conflict instead of dead. Reason: {matched.judgment_reason or 'n/a'}",
                        )
                    )
                else:
                    score.failures.append(
                        FailureRecord(
                            setup=setup,
                            slug=key.slug,
                            kind="dead_missed_kill",
                            gold_claim=gold.claim,
                            predicted_claim=matched.claim,
                            source_message_id=gold.source_message_id,
                            detail="Gold dead fact remained live in prediction.",
                        )
                    )
            elif gold.status == "conflict" and matched is not None:
                score.gold_conflict_matched += 1

        conflict_groups: dict[str, list[GoldFact]] = defaultdict(list)
        for gold in key.facts:
            if gold.status == "conflict" and gold.conflict_group_id:
                conflict_groups[gold.conflict_group_id].append(gold)

        for group_id, group_facts in conflict_groups.items():
            score.gold_conflict_groups += 1
            matched_group = [matches.get(g.id) for g in group_facts]
            all_present = all(m is not None for m in matched_group)
            all_conflict = all(m is not None and m.status == "conflict" for m in matched_group)
            if all_present and all_conflict:
                score.conflicts_caught += 1
            else:
                detail_statuses = ", ".join(
                    m.status if m is not None else "missing" for m in matched_group
                )
                score.failures.append(
                    FailureRecord(
                        setup=setup,
                        slug=key.slug,
                        kind="missed_conflict",
                        gold_claim=" | ".join(g.claim for g in group_facts),
                        predicted_claim=" | ".join(m.claim if m else "<missing>" for m in matched_group),
                        source_message_id=", ".join(g.source_message_id for g in group_facts),
                        detail=f"Conflict group '{group_id}' was not caught as conflict ({detail_statuses}).",
                    )
                )

    return score


def format_summary_markdown(scores: list[SetupScore]) -> str:
    """Render side-by-side extraction, judgment, evidence, and efficiency tables."""
    lines = [
        "# Eval Summary",
        "",
        "## Judgment (end-to-end and conditioned on matched claims)",
        "",
        "| Setup | Scored | Failed | Live kept (of gold) | Live kept (of matched) | Live flagged conflict | Wrongly killed | Dead caught | Conflicts caught | False conflicts |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in scores:
        lines.append(
            f"| {s.setup} | {s.threads_scored} | {s.threads_failed} "
            f"| {s.live_facts_kept}/{s.gold_live_total} ({s.live_kept_rate:.0%}) "
            f"| {s.live_facts_kept}/{s.gold_live_matched} ({s.live_kept_matched_rate:.0%}) "
            f"| {s.live_facts_flagged_conflict}/{s.gold_live_matched} "
            f"| {s.live_facts_wrongly_killed}/{s.gold_live_total} ({s.wrong_kill_rate:.0%}) "
            f"| {s.dead_facts_caught}/{s.gold_dead_total} ({s.dead_caught_rate:.0%}) "
            f"| {s.conflicts_caught}/{s.gold_conflict_groups} ({s.conflict_catch_rate:.0%}) "
            f"| {s.false_conflicts}/{s.non_conflict_matched} ({s.false_conflict_rate:.0%}) |"
        )
    lines.extend([
        "",
        "## Extraction, Evidence & Efficiency",
        "",
        "| Setup | Matched | Missed | Extra facts | Unverified evidence | Evidence failures (empty / ws / wrong msg / altered) | Avg latency (s) | Tokens (in / out) |",
        "|---|---:|---:|---:|---:|---|---:|---:|",
    ])
    for s in scores:
        ef = s.evidence_failure_counts
        breakdown = f"{ef.get('empty', 0)} / {ef.get('whitespace_only', 0)} / {ef.get('wrong_message', 0)} / {ef.get('altered', 0)}"
        lines.append(
            f"| {s.setup} | {s.gold_claims_matched}/{s.gold_total} ({s.extraction_recall:.0%}) "
            f"| {s.missed_extractions} | {s.extra_predicted_facts} "
            f"| {s.unverified_evidence_count}/{s.predicted_total} ({s.unverified_evidence_rate:.0%}) "
            f"| {breakdown} | {s.avg_latency_s:.2f} | {s.total_prompt_tokens} / {s.total_completion_tokens} |"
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
