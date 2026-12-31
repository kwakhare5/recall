from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from app.groq import GROQ_CHAT_URL, accumulate_usage, groq_chat_json
from app.http_retry import parse_with_single_retry
from app.judge.lookup import NeighborFact

JudgmentKind = Literal["kill", "confirm", "conflict", "unrelated"]

SYSTEM_PROMPT = """You compare one new atomic project decision (Fact) against existing Facts in the same Card.
Choose exactly one judgment:
- "kill": ONLY when the new Fact explicitly supersedes, replaces, or reverses an existing Fact with clear intent or authority.
- "confirm": The new Fact agrees with or reinforces an existing Fact.
- "conflict": The new Fact clashes with an existing Fact AND it is unclear which one wins, OR it is a close call, OR authority/scope is ambiguous. NEVER guess a kill.
- "unrelated": The new Fact is about a different decision or topic despite similar wording.

Rules:
- Check evidence_quote, evidence_verified, lane, message_kind, author_association, review_state, pr_merged, replaces_fact_id, and sibling_conflict_claims for scope or authority differences before flagging a "kill" or "conflict".
- When judgment is "kill", "confirm", or "conflict", target_fact_id MUST be copied verbatim from the provided candidate fact ids.
- When judgment is "unrelated", target_fact_id MUST be null.
- Keep reason short and plain (one sentence).
- Respond with strict JSON matching:
  {"judgment": "kill|confirm|conflict|unrelated", "target_fact_id": "<id or null>", "reason": "..."}
"""

FRONTIER_SYSTEM_PROMPT = """You compare one new atomic project decision (Fact) against existing Facts in the same Card.
Choose exactly one judgment:
- "kill": ONLY when the new Fact explicitly supersedes, replaces, or reverses an existing Fact with clear intent or authority.
- "confirm": The new Fact agrees with or reinforces an existing Fact.
- "conflict": The new Fact clashes with an existing Fact AND it is unclear which one wins, OR it is a close call, OR authority/scope is ambiguous. NEVER guess a kill.
- "unrelated": The new Fact is about a different decision or topic despite similar wording.

Rules:
- Check evidence_quote, evidence_verified, lane, message_kind, author_association, review_state, pr_merged, replaces_fact_id, and sibling_conflict_claims for scope or authority differences before flagging a "kill" or "conflict".
- When judgment is "kill", "confirm", or "conflict", target_fact_id MUST be copied verbatim from the provided candidate fact ids.
- When judgment is "unrelated", target_fact_id MUST be null.
- Keep reason short and plain (one sentence).
- Include "confidence" between 0.0 and 1.0 (null only if unsure).
- Respond with strict JSON matching:
  {"judgment": "kill|confirm|conflict|unrelated", "target_fact_id": "<id or null>", "reason": "...", "confidence": 0.0}
"""

JUDGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["judgment", "target_fact_id", "reason"],
    "properties": {
        "judgment": {
            "type": "string",
            "enum": ["kill", "confirm", "conflict", "unrelated"],
        },
        "target_fact_id": {"type": ["string", "null"]},
        "reason": {"type": "string"},
    },
}

FRONTIER_JUDGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["judgment", "target_fact_id", "reason", "confidence"],
    "properties": {
        "judgment": {
            "type": "string",
            "enum": ["kill", "confirm", "conflict", "unrelated"],
        },
        "target_fact_id": {"type": ["string", "null"]},
        "reason": {"type": "string"},
        "confidence": {"type": ["number", "null"]},
    },
}

BATCH_SYSTEM_PROMPT = """You compare multiple independent new atomic project decisions (Facts) against each item's existing Facts in the same Card.
For every item in "items", choose exactly one judgment:
- "kill": ONLY when the new Fact explicitly supersedes, replaces, or reverses one of that item's existing Facts with clear intent or authority.
- "confirm": The new Fact agrees with or reinforces one of that item's existing Facts.
- "conflict": The new Fact clashes with one of that item's existing Facts AND it is unclear which one wins, OR it is a close call, OR authority/scope is ambiguous. NEVER guess a kill.
- "unrelated": The new Fact is about a different decision or topic despite similar wording.

Rules:
- Return exactly one judgment per input item, copying each item's "id" verbatim.
- Check evidence_quote, evidence_verified, lane, message_kind, author_association, review_state, pr_merged, replaces_fact_id, and sibling_conflict_claims for scope or authority differences before flagging a "kill" or "conflict".
- When judgment is "kill", "confirm", or "conflict", target_fact_id MUST be copied verbatim from THAT item's existing_candidates ids.
- When judgment is "unrelated", target_fact_id MUST be null.
- Keep reason short and plain (one sentence).
- Respond with strict JSON matching:
  {"judgments": [{"id": "...", "judgment": "kill|confirm|conflict|unrelated", "target_fact_id": "<id or null>", "reason": "..."}]}
"""

BATCH_JUDGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["judgments"],
    "properties": {
        "judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "judgment", "target_fact_id", "reason"],
                "properties": {
                    "id": {"type": "string"},
                    "judgment": {
                        "type": "string",
                        "enum": ["kill", "confirm", "conflict", "unrelated"],
                    },
                    "target_fact_id": {"type": ["string", "null"]},
                    "reason": {"type": "string"},
                },
            },
        }
    },
}


class _RawJudgment(BaseModel):
    judgment: JudgmentKind
    target_fact_id: str | None = None
    reason: str = Field(min_length=1)
    confidence: float | None = None


class _RawBatchJudgmentItem(BaseModel):
    id: str = Field(min_length=1)
    judgment: JudgmentKind
    target_fact_id: str | None = None
    reason: str = Field(min_length=1)
    confidence: float | None = None


class _RawBatchJudgment(BaseModel):
    judgments: list[_RawBatchJudgmentItem]


@dataclass(frozen=True)
class BatchJudgmentItem:
    id: str
    claim: str
    author: str
    date: str
    candidates: list[NeighborFact]
    evidence_quote: str = ""
    message_kind: str = "raw"
    lane: str = ""
    evidence_verified: bool = True
    author_association: str | None = None
    review_state: str | None = None
    pr_merged: bool | None = None


@dataclass(frozen=True)
class JudgmentResult:
    judgment: JudgmentKind
    target_fact_id: str | None
    reason: str
    confidence: float | None = None


def should_escalate_to_frontier(
    judgment: JudgmentResult,
    candidates: Sequence[NeighborFact],
    *,
    evidence_verified: bool = True,
) -> bool:
    """Return True when a judgment is risky enough for optional frontier-model review."""
    if judgment.judgment == "kill":
        return True
    if not evidence_verified:
        return True
    if not candidates:
        return False
    target_sim: float | None = None
    if judgment.target_fact_id is not None:
        matched = next((c for c in candidates if c.id == judgment.target_fact_id), None)
        if matched is not None:
            target_sim = matched.similarity
    sim = target_sim if target_sim is not None else max(c.similarity for c in candidates)
    return 0.65 <= sim <= 0.82


def _normalize_batch_item(item: BatchJudgmentItem | Mapping[str, Any]) -> BatchJudgmentItem:
    if isinstance(item, BatchJudgmentItem):
        return item
    return BatchJudgmentItem(
        id=str(item["id"]),
        claim=str(item["claim"]),
        author=str(item["author"]),
        date=str(item["date"]),
        candidates=list(item["candidates"]),
        evidence_quote=str(item.get("evidence_quote", "")),
        message_kind=str(item.get("message_kind", "raw")),
        lane=str(item.get("lane", "")),
        evidence_verified=bool(item.get("evidence_verified", True)),
        author_association=item.get("author_association"),
        review_state=item.get("review_state"),
        pr_merged=item.get("pr_merged"),
    )


def _finalize_judgment(
    *,
    judgment: JudgmentKind,
    target_fact_id: str | None,
    reason: str,
    candidate_ids: set[str],
    confidence: float | None = None,
) -> JudgmentResult:
    clean_reason = reason.strip()
    clamped_conf: float | None = None
    if confidence is not None:
        raw_conf = float(confidence)
        if math.isfinite(raw_conf):
            clamped_conf = max(0.0, min(1.0, raw_conf))
    if judgment == "unrelated":
        return JudgmentResult(
            judgment="unrelated",
            target_fact_id=None,
            reason=clean_reason,
            confidence=clamped_conf,
        )

    if target_fact_id is None or target_fact_id not in candidate_ids:
        return JudgmentResult(
            judgment="unrelated",
            target_fact_id=None,
            reason=f"Model returned an unknown target fact; kept unrelated for safety. ({clean_reason})",
            confidence=clamped_conf,
        )

    return JudgmentResult(
        judgment=judgment,
        target_fact_id=target_fact_id,
        reason=clean_reason,
        confidence=clamped_conf,
    )


def _build_item_payload(
    *,
    claim: str,
    author: str,
    date: str,
    candidates: list[NeighborFact],
    evidence_quote: str = "",
    message_kind: str = "raw",
    lane: str = "",
    evidence_verified: bool = True,
    author_association: str | None = None,
    review_state: str | None = None,
    pr_merged: bool | None = None,
) -> dict[str, Any]:
    new_fact: dict[str, Any] = {
        "claim": claim,
        "author": author,
        "date": date,
        "message_kind": message_kind,
        "evidence_verified": evidence_verified,
    }
    if lane and lane.strip():
        new_fact["lane"] = lane.strip().lower()
    if evidence_quote.strip():
        new_fact["evidence_quote"] = evidence_quote
    if author_association:
        new_fact["author_association"] = author_association
    if review_state:
        new_fact["review_state"] = review_state
    if pr_merged is not None:
        new_fact["pr_merged"] = pr_merged

    existing_candidates: list[dict[str, Any]] = []
    for c in candidates:
        entry: dict[str, Any] = {
            "id": c.id,
            "claim": c.claim,
            "lane": c.lane,
            "author": c.author,
            "date": c.date.isoformat(),
            "status": c.status,
            "message_kind": c.message_kind,
            "evidence_verified": c.evidence_verified,
            "similarity": round(c.similarity, 4),
        }
        if c.evidence_quote and c.evidence_quote.strip():
            entry["evidence_quote"] = c.evidence_quote
        if c.author_association:
            entry["author_association"] = c.author_association
        if c.review_state:
            entry["review_state"] = c.review_state
        if c.pr_merged is not None:
            entry["pr_merged"] = c.pr_merged
        if c.replaces_fact_id:
            entry["replaces_fact_id"] = c.replaces_fact_id
        if c.sibling_conflict_claims:
            entry["sibling_conflict_claims"] = list(c.sibling_conflict_claims)
        existing_candidates.append(entry)

    return {
        "new_fact": new_fact,
        "existing_candidates": existing_candidates,
    }


def _build_user_prompt(
    *,
    claim: str,
    author: str,
    date: str,
    candidates: list[NeighborFact],
    evidence_quote: str = "",
    message_kind: str = "raw",
    lane: str = "",
    evidence_verified: bool = True,
    author_association: str | None = None,
    review_state: str | None = None,
    pr_merged: bool | None = None,
) -> str:
    payload = _build_item_payload(
        claim=claim,
        author=author,
        date=date,
        candidates=candidates,
        evidence_quote=evidence_quote,
        message_kind=message_kind,
        lane=lane,
        evidence_verified=evidence_verified,
        author_association=author_association,
        review_state=review_state,
        pr_merged=pr_merged,
    )
    return json.dumps(payload, ensure_ascii=False)


def judge_fact(
    *,
    claim: str,
    author: str,
    date: str,
    candidates: list[NeighborFact],
    api_key: str,
    model: str | None,
    evidence_quote: str = "",
    message_kind: str = "raw",
    lane: str = "",
    evidence_verified: bool = True,
    author_association: str | None = None,
    review_state: str | None = None,
    pr_merged: bool | None = None,
    request_confidence: bool = False,
    api_url: str = GROQ_CHAT_URL,
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> JudgmentResult:
    """Judge one candidate Fact against its retrieved neighbors using conservative rules."""
    if not candidates:
        return JudgmentResult(
            judgment="unrelated",
            target_fact_id=None,
            reason="No similar existing facts in this card.",
        )

    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: JUDGMENT_MODEL")
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_CHAT_API_KEY or GROQ_API_KEY")

    candidate_ids = {c.id for c in candidates}
    user_prompt = _build_user_prompt(
        claim=claim,
        author=author,
        date=date,
        candidates=candidates,
        evidence_quote=evidence_quote,
        message_kind=message_kind,
        lane=lane,
        evidence_verified=evidence_verified,
        author_association=author_association,
        review_state=review_state,
        pr_merged=pr_merged,
    )
    sys_prompt = FRONTIER_SYSTEM_PROMPT if request_confidence else SYSTEM_PROMPT
    schema = FRONTIER_JUDGMENT_SCHEMA if request_confidence else JUDGMENT_SCHEMA

    def _call() -> str:
        content, usage = groq_chat_json(
            api_key=api_key,
            model=model,
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            api_url=api_url,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            json_schema=schema,
            schema_name="fact_judgment",
            client=client,
        )
        accumulate_usage(usage_out, usage)
        return content

    parsed = parse_with_single_retry(
        _call,
        _RawJudgment.model_validate_json,
        "Chat API returned invalid judgment JSON",
    )

    return _finalize_judgment(
        judgment=parsed.judgment,
        target_fact_id=parsed.target_fact_id,
        reason=parsed.reason,
        candidate_ids=candidate_ids,
        confidence=parsed.confidence,
    )


def judge_facts_batch(
    items: Sequence[BatchJudgmentItem | Mapping[str, Any]],
    *,
    api_key: str,
    model: str | None,
    api_url: str = GROQ_CHAT_URL,
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> list[JudgmentResult]:
    """Judge multiple independent candidate Facts in one call, falling back per-item on invalid batch output."""
    if not items:
        return []

    normalized = [_normalize_batch_item(item) for item in items]
    results: list[JudgmentResult | None] = [None] * len(normalized)
    active_positions: list[int] = []

    for idx, item in enumerate(normalized):
        if not item.candidates:
            results[idx] = JudgmentResult(
                judgment="unrelated",
                target_fact_id=None,
                reason="No similar existing facts in this card.",
            )
        else:
            active_positions.append(idx)

    if not active_positions:
        return [r for r in results if r is not None]

    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: JUDGMENT_MODEL")
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_CHAT_API_KEY or GROQ_API_KEY")

    if len(active_positions) == 1:
        pos = active_positions[0]
        item = normalized[pos]
        results[pos] = judge_fact(
            claim=item.claim,
            author=item.author,
            date=item.date,
            candidates=item.candidates,
            api_key=api_key,
            model=model,
            evidence_quote=item.evidence_quote,
            message_kind=item.message_kind,
            lane=item.lane,
            evidence_verified=item.evidence_verified,
            author_association=item.author_association,
            review_state=item.review_state,
            pr_merged=item.pr_merged,
            api_url=api_url,
            client=client,
            usage_out=usage_out,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        return [r for r in results if r is not None]

    active_items = [normalized[pos] for pos in active_positions]
    expected_ids = [item.id for item in active_items]
    batch_payload = {
        "items": [
            {
                "id": item.id,
                **_build_item_payload(
                    claim=item.claim,
                    author=item.author,
                    date=item.date,
                    candidates=item.candidates,
                    evidence_quote=item.evidence_quote,
                    message_kind=item.message_kind,
                    lane=item.lane,
                    evidence_verified=item.evidence_verified,
                    author_association=item.author_association,
                    review_state=item.review_state,
                    pr_merged=item.pr_merged,
                ),
            }
            for item in active_items
        ]
    }
    user_prompt = json.dumps(batch_payload, ensure_ascii=False)

    try:
        content, usage = groq_chat_json(
            api_key=api_key,
            model=model,
            system_prompt=BATCH_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            api_url=api_url,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            json_schema=BATCH_JUDGMENT_SCHEMA,
            schema_name="fact_judgment_batch",
            client=client,
        )
        accumulate_usage(usage_out, usage)
        parsed = _RawBatchJudgment.model_validate_json(content)
        seen_ids = [j.id for j in parsed.judgments]
        if len(seen_ids) != len(set(seen_ids)) or set(seen_ids) != set(expected_ids):
            raise ValueError("Batch judgment IDs did not match input items")
        by_id = {j.id: j for j in parsed.judgments}
        for pos in active_positions:
            item = normalized[pos]
            raw = by_id[item.id]
            results[pos] = _finalize_judgment(
                judgment=raw.judgment,
                target_fact_id=raw.target_fact_id,
                reason=raw.reason,
                candidate_ids={c.id for c in item.candidates},
                confidence=raw.confidence,
            )
    except (ValueError, TypeError):
        for pos in active_positions:
            item = normalized[pos]
            results[pos] = judge_fact(
                claim=item.claim,
                author=item.author,
                date=item.date,
                candidates=item.candidates,
                api_key=api_key,
                model=model,
                evidence_quote=item.evidence_quote,
                message_kind=item.message_kind,
                lane=item.lane,
                evidence_verified=item.evidence_verified,
                author_association=item.author_association,
                review_state=item.review_state,
                pr_merged=item.pr_merged,
                api_url=api_url,
                client=client,
                usage_out=usage_out,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )

    return [r for r in results if r is not None]
