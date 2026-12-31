from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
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
  {"facts": [{"source_message_id": "...", "claim": "...", "lane": "...", "evidence_quote": "..."}]}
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
                    "evidence_quote",
                ],
                "properties": {
                    "source_message_id": {"type": "string"},
                    "claim": {"type": "string"},
                    "lane": {"type": "string"},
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


def _chunk_messages(
    messages: list[StoredMessage],
    *,
    max_messages: int,
    max_chars: int | None = None,
) -> list[list[StoredMessage]]:
    """Group messages into ordered chunks honoring max_messages and optional max_chars budget."""
    if max_messages <= 0:
        raise ValueError("max_messages must be positive")
    if max_chars is not None and max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not messages:
        return []
    if max_chars is None:
        return [
            messages[start_idx : start_idx + max_messages]
            for start_idx in range(0, len(messages), max_messages)
        ]

    chunks: list[list[StoredMessage]] = []
    current: list[StoredMessage] = []
    current_chars = 0

    for msg in messages:
        msg_chars = len(msg.body)
        if msg_chars > max_chars:
            if current:
                chunks.append(current)
                current = []
                current_chars = 0
            chunks.append([msg])
            continue

        if current and (len(current) >= max_messages or current_chars + msg_chars > max_chars):
            chunks.append(current)
            current = []
            current_chars = 0

        current.append(msg)
        current_chars += msg_chars

    if current:
        chunks.append(current)
    return chunks


def extract_facts(
    messages: list[StoredMessage],
    *,
    api_key: str,
    model: str | None,
    api_url: str = GROQ_CHAT_URL,
    batch_size: int = 2,
    max_chunk_chars: int | None = None,
    parallel: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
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
    if max_chunk_chars is not None and max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be positive")
    if not messages:
        return []

    ordered_messages = sorted(messages, key=lambda msg: (msg.posted_at, msg.external_message_id))
    effective_max_messages = batch_size if max_chunk_chars is None else max(batch_size, 6)
    chunks = _chunk_messages(
        ordered_messages,
        max_messages=effective_max_messages,
        max_chars=max_chunk_chars,
    )
    pace_lock = threading.Lock()
    usage_lock = threading.Lock()

    def _process_chunk(chunk: list[StoredMessage]) -> list[CandidateFact]:
        chunk_by_id = {msg.id: msg for msg in chunk}
        user_prompt = _build_user_prompt(chunk)

        def _call(prompt: str = user_prompt) -> str:
            if before_call is not None:
                with pace_lock:
                    before_call()
            content, usage = groq_chat_json(
                api_key=api_key,
                model=model,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=prompt,
                api_url=api_url,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                json_schema=FACT_BATCH_SCHEMA,
                schema_name="fact_batch",
                client=client,
            )
            if usage_out is not None:
                with usage_lock:
                    accumulate_usage(usage_out, usage)
            return content

        parsed = parse_with_single_retry(
            _call,
            _RawFactBatch.model_validate_json,
            "Chat API returned invalid fact JSON",
        )

        chunk_results: list[CandidateFact] = []
        for raw in parsed.facts:
            source_msg = chunk_by_id.get(raw.source_message_id)
            if source_msg is None:
                continue
            start, end, verified = verify_evidence_span(source_msg.body, raw.evidence_quote)
            chunk_results.append(
                CandidateFact(
                    source_message_id=raw.source_message_id,
                    claim=raw.claim.strip(),
                    lane=raw.lane.strip().lower(),
                    author=source_msg.author,
                    date=source_msg.posted_at.date().isoformat(),
                    evidence_quote=raw.evidence_quote,
                    evidence_start=start,
                    evidence_end=end,
                    evidence_verified=verified,
                )
            )
        return chunk_results

    if parallel and len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as executor:
            chunk_outputs = list(executor.map(_process_chunk, chunks))
    else:
        chunk_outputs = [_process_chunk(chunk) for chunk in chunks]

    results: list[CandidateFact] = []
    for chunk_results in chunk_outputs:
        results.extend(chunk_results)
    return results
