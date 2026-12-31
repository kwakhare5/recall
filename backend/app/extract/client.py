from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.extract.verify import verify_evidence_span
from app.groq import GROQ_CHAT_URL, accumulate_usage, groq_chat_json
from app.http_retry import parse_with_single_retry
from app.ingest.service import StoredMessage

SYSTEM_PROMPT = """You extract atomic project claims (Facts) from thread messages.
A Fact is one concrete claim true at a point in time that can stay true, be replaced, or conflict with another claim:
- decisions, approvals, rejections, or retractions
- concrete proposals, design rules, defaults, or constraints (including in the opening issue/PR post)
- factual technical findings about how the system behaves right now
Rules:
- One atomic claim per Fact. Never combine two separate claims with "and" into one Fact.
- Skip jokes, opinions, greetings, "+1" replies, status pings, automated CI/deploy/preview notices, and bare version/traceback dumps.
- Keep resolution and code-review claims from bots when they describe real fixes, changes, or technical issues.
- Use a short lowercase lane label (e.g. "auth", "rate limit", "deploy").
- evidence_quote MUST be an exact verbatim substring copied character-for-character (including markdown, backticks, punctuation, and casing) from that exact message body.
- Respond with strict JSON matching:
  {"facts": [{"source_message_id": "...", "claim": "...", "lane": "...", "author": "...", "date": "YYYY-MM-DD", "evidence_quote": "..."}]}
"""

FACT_BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["facts"],
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "source_message_id",
                    "claim",
                    "lane",
                    "author",
                    "date",
                    "evidence_quote",
                ],
                "properties": {
                    "source_message_id": {"type": "string"},
                    "claim": {"type": "string"},
                    "lane": {"type": "string"},
                    "author": {"type": "string"},
                    "date": {"type": "string"},
                    "evidence_quote": {"type": "string"},
                },
            },
        }
    },
}


class _RawFact(BaseModel):
    source_message_id: str
    claim: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    author: str = Field(min_length=1)
    date: str = Field(min_length=1)
    evidence_quote: str


class _RawFactBatch(BaseModel):
    facts: list[_RawFact]


@dataclass(frozen=True)
class CandidateFact:
    source_message_id: str
    claim: str
    lane: str
    author: str
    date: str
    evidence_quote: str
    evidence_start: int | None
    evidence_end: int | None
    evidence_verified: bool


def _build_user_prompt(messages: list[StoredMessage]) -> str:
    payload = [
        {
            "source_message_id": msg.id,
            "author": msg.author,
            "date": msg.posted_at.date().isoformat(),
            "body": msg.body,
        }
        for msg in messages
    ]
    return json.dumps({"messages": payload}, ensure_ascii=False)


def extract_facts(
    messages: list[StoredMessage],
    *,
    api_key: str,
    model: str | None,
    api_url: str = GROQ_CHAT_URL,
    batch_size: int = 2,
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
    before_call: Callable[[], None] | None = None,
) -> list[CandidateFact]:
    """Extract atomic Facts from new messages via the chat API and verify every quote verbatim."""
    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: EXTRACTION_MODEL")
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_CHAT_API_KEY or GROQ_API_KEY")
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    if not messages:
        return []

    ordered_messages = sorted(messages, key=lambda msg: (msg.posted_at, msg.external_message_id))
    results: list[CandidateFact] = []

    for start_idx in range(0, len(ordered_messages), batch_size):
        chunk = ordered_messages[start_idx : start_idx + batch_size]
        chunk_by_id = {msg.id: msg for msg in chunk}
        user_prompt = _build_user_prompt(chunk)

        def _call(prompt: str = user_prompt) -> str:
            if before_call is not None:
                before_call()
            content, usage = groq_chat_json(
                api_key=api_key,
                model=model,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=prompt,
                api_url=api_url,
                json_schema=FACT_BATCH_SCHEMA,
                schema_name="fact_batch",
                client=client,
            )
            accumulate_usage(usage_out, usage)
            return content

        parsed = parse_with_single_retry(
            _call,
            _RawFactBatch.model_validate_json,
            "Chat API returned invalid fact JSON",
        )

        for raw in parsed.facts:
            source_msg = chunk_by_id.get(raw.source_message_id)
            if source_msg is None:
                continue
            start, end, verified = verify_evidence_span(source_msg.body, raw.evidence_quote)
            results.append(
                CandidateFact(
                    source_message_id=raw.source_message_id,
                    claim=raw.claim.strip(),
                    lane=raw.lane.strip().lower(),
                    author=raw.author.strip(),
                    date=raw.date.strip(),
                    evidence_quote=raw.evidence_quote,
                    evidence_start=start,
                    evidence_end=end,
                    evidence_verified=verified,
                )
            )
    return results
