from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from app.judge.lookup import NeighborFact

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

JudgmentKind = Literal["kill", "confirm", "conflict", "unrelated"]

SYSTEM_PROMPT = """You compare one new atomic project decision (Fact) against existing Facts in the same Card.
Choose exactly one judgment:
- "kill": ONLY when the new Fact explicitly supersedes, replaces, or reverses an existing Fact with clear intent or authority.
- "confirm": The new Fact agrees with or reinforces an existing Fact.
- "conflict": The new Fact clashes with an existing Fact AND it is unclear which one wins, OR it is a close call, OR authority/scope is ambiguous. NEVER guess a kill.
- "unrelated": The new Fact is about a different decision or topic despite similar wording.

Rules:
- When judgment is "kill", "confirm", or "conflict", target_fact_id MUST be copied verbatim from the provided candidate fact ids.
- When judgment is "unrelated", target_fact_id MUST be null.
- Keep reason short and plain (one sentence).
- Respond with strict JSON matching:
  {"judgment": "kill|confirm|conflict|unrelated", "target_fact_id": "<id or null>", "reason": "..."}
"""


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
) -> str:
    payload = {
        "new_fact": {
            "claim": claim,
            "author": author,
            "date": date,
        },
        "existing_candidates": [
            {
                "id": c.id,
                "claim": c.claim,
                "lane": c.lane,
                "author": c.author,
                "date": c.date.isoformat(),
                "status": c.status,
                "similarity": round(c.similarity, 4),
            }
            for c in candidates
        ],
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
    client: httpx.Client | None = None,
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
        raise RuntimeError("Missing required environment variable: GROQ_API_KEY")

    candidate_ids = {c.id for c in candidates}
    request_body = {
        "model": model.strip(),
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": _build_user_prompt(
                    claim=claim,
                    author=author,
                    date=date,
                    candidates=candidates,
                ),
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }

    def _run(http_client: httpx.Client) -> JudgmentResult:
        response = http_client.post(GROQ_CHAT_URL, headers=headers, json=request_body)
        response.raise_for_status()
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Unexpected Groq judgment response shape") from exc

        try:
            parsed = _RawJudgment.model_validate_json(content)
        except Exception as exc:
            raise ValueError("Groq returned invalid judgment JSON") from exc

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

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=60.0) as managed_client:
        return _run(managed_client)
