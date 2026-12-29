from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.extract.verify import verify_evidence_span
from app.groq import GROQ_CHAT_URL, accumulate_usage, groq_chat_json
from app.ingest.service import StoredMessage

SYSTEM_PROMPT = """You extract atomic project decisions (Facts) from thread messages.
Rules:
- One atomic claim per Fact. Never merge two claims into one.
- Skip jokes, opinions, "+1" replies, and vague chatter.
- Use a short lowercase lane label (e.g. "auth", "rate limit", "deploy").
- evidence_quote MUST be an exact verbatim substring copied from that exact message body.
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
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
) -> list[CandidateFact]:
    """Extract atomic Facts from new messages via the chat API and verify every quote verbatim."""
    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: EXTRACTION_MODEL")
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_CHAT_API_KEY or GROQ_API_KEY")
    if not messages:
        return []

    messages_by_id = {msg.id: msg for msg in messages}
    user_prompt = _build_user_prompt(messages)

    parsed: _RawFactBatch | None = None
    for attempt in range(2):
        content, usage = groq_chat_json(
            api_key=api_key,
            model=model,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            api_url=api_url,
            json_schema=FACT_BATCH_SCHEMA,
            schema_name="fact_batch",
            client=client,
        )
        accumulate_usage(usage_out, usage)
        try:
            parsed = _RawFactBatch.model_validate_json(content)
            break
        except (ValueError, TypeError) as exc:
            if attempt == 1:
                raise ValueError("Chat API returned invalid fact JSON") from exc

    assert parsed is not None

    results: list[CandidateFact] = []
    for raw in parsed.facts:
        source_msg = messages_by_id.get(raw.source_message_id)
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
