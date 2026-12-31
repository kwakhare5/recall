from __future__ import annotations

import json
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
- Check evidence_quote and message_kind for scope or authority differences before flagging a "kill" or "conflict".
- When judgment is "kill", "confirm", or "conflict", target_fact_id MUST be copied verbatim from the provided candidate fact ids.
- When judgment is "unrelated", target_fact_id MUST be null.
- Keep reason short and plain (one sentence).
- Respond with strict JSON matching:
  {"judgment": "kill|confirm|conflict|unrelated", "target_fact_id": "<id or null>", "reason": "..."}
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


class _RawJudgment(BaseModel):
    judgment: JudgmentKind
    target_fact_id: str | None = None
    reason: str = Field(min_length=1)


@dataclass(frozen=True)
class JudgmentResult:
    judgment: JudgmentKind
    target_fact_id: str | None
    reason: str


def _build_user_prompt(
    *,
    claim: str,
    author: str,
    date: str,
    candidates: list[NeighborFact],
    evidence_quote: str = "",
    message_kind: str = "raw",
) -> str:
    new_fact: dict[str, Any] = {
        "claim": claim,
        "author": author,
        "date": date,
        "message_kind": message_kind,
    }
    if evidence_quote.strip():
        new_fact["evidence_quote"] = evidence_quote

    existing_candidates: list[dict[str, Any]] = []
    for c in candidates:
        item: dict[str, Any] = {
            "id": c.id,
            "claim": c.claim,
            "lane": c.lane,
            "author": c.author,
            "date": c.date.isoformat(),
            "status": c.status,
            "message_kind": c.message_kind,
            "similarity": round(c.similarity, 4),
        }
        if c.evidence_quote and c.evidence_quote.strip():
            item["evidence_quote"] = c.evidence_quote
        existing_candidates.append(item)

    payload = {
        "new_fact": new_fact,
        "existing_candidates": existing_candidates,
    }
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
    api_url: str = GROQ_CHAT_URL,
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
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
    )

    def _call() -> str:
        content, usage = groq_chat_json(
            api_key=api_key,
            model=model,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            api_url=api_url,
            json_schema=JUDGMENT_SCHEMA,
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

    reason = parsed.reason.strip()
    if parsed.judgment == "unrelated":
        return JudgmentResult(judgment="unrelated", target_fact_id=None, reason=reason)

    if parsed.target_fact_id is None or parsed.target_fact_id not in candidate_ids:
        top_id = candidates[0].id
        return JudgmentResult(
            judgment="conflict",
            target_fact_id=top_id,
            reason=f"Model returned an unknown target fact; flagged as conflict for review. ({reason})",
        )

    return JudgmentResult(
        judgment=parsed.judgment,
        target_fact_id=parsed.target_fact_id,
        reason=reason,
    )
