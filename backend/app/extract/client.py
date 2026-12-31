from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Sequence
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
- Use a short lowercase lane label (e.g. "auth", "rate limit", "deploy"). When existing_lanes is provided, reuse an existing lane label if it fits instead of inventing a synonym.
- If context_only is provided, use it only to understand short replies (e.g. "agreed, drop that"); NEVER emit Facts with a source_message_id from context_only.
- If a PR review comment includes path or diff_hunk (and source_title), use them to understand what the comment refers to while quoting only from body.
- evidence_quote MUST be an exact verbatim substring copied character-for-character (including markdown, backticks, punctuation, and casing) from that exact message body.
- Respond with strict JSON matching:
  {"facts": [{"source_message_id": "...", "claim": "...", "lane": "...", "evidence_quote": "..."}]}
"""

QUOTE_REPAIR_SYSTEM_PROMPT = """You fix one evidence quote so it matches the source message body verbatim.
Copy the single exact substring character-for-character (including markdown, backticks, punctuation, and casing) from body that directly supports claim.
If no substring in body supports claim, return an empty string "".
Respond with strict JSON matching: {"evidence_quote": "..."}"""

QUOTE_REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["evidence_quote"],
    "properties": {
        "evidence_quote": {"type": "string"},
    },
}

_MAX_DIFF_HUNK_CHARS = 800
_MAX_CONTEXT_BODY_CHARS = 600
_DEDUP_JACCARD_THRESHOLD = 0.85
_TOKEN_RE = re.compile(r"[a-z0-9_]+")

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


class _RawQuoteRepair(BaseModel):
    evidence_quote: str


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


def _normalize_claim_tokens(claim: str) -> tuple[str, set[str]]:
    tokens = _TOKEN_RE.findall(claim.lower())
    return " ".join(tokens), set(tokens)


def deduplicate_intra_message_claims(candidates: list[CandidateFact]) -> list[CandidateFact]:
    """Drop exact or near-duplicate claims extracted from the same source_message_id.

    Prefers verified evidence over unverified when two claims collide.
    """
    if len(candidates) <= 1:
        return list(candidates)

    kept: list[CandidateFact] = []
    seen_by_msg: dict[str, list[tuple[int, str, set[str], str]]] = {}

    for candidate in candidates:
        norm_text, tokens = _normalize_claim_tokens(candidate.claim)
        prior_entries = seen_by_msg.setdefault(candidate.source_message_id, [])
        dup_pos: int | None = None

        for kept_idx, prev_norm, prev_tokens, prev_lane in prior_entries:
            if norm_text and norm_text == prev_norm:
                dup_pos = kept_idx
                break
            if tokens and prev_tokens:
                union = tokens | prev_tokens
                jaccard = len(tokens & prev_tokens) / len(union)
                if jaccard >= _DEDUP_JACCARD_THRESHOLD and (
                    candidate.lane == prev_lane or min(len(tokens), len(prev_tokens)) >= 4
                ):
                    dup_pos = kept_idx
                    break

        if dup_pos is not None:
            if candidate.evidence_verified and not kept[dup_pos].evidence_verified:
                kept[dup_pos] = candidate
            continue

        kept_idx = len(kept)
        kept.append(candidate)
        prior_entries.append((kept_idx, norm_text, tokens, candidate.lane))

    return kept


def _message_has_review_context(msg: StoredMessage) -> bool:
    return bool(
        msg.path
        or msg.diff_hunk
        or msg.external_message_id.startswith("review_comment:")
        or msg.external_message_id.startswith("review:")
    )


def _build_user_prompt(
    messages: list[StoredMessage],
    *,
    existing_lanes: Sequence[str] | None = None,
    context_messages: Sequence[StoredMessage] | None = None,
    source_title: str | None = None,
) -> str:
    payload_messages: list[dict[str, Any]] = []
    for msg in messages:
        entry: dict[str, Any] = {
            "source_message_id": msg.id,
            "author": msg.author,
            "date": msg.posted_at.date().isoformat(),
            "body": msg.body,
        }
        if msg.path:
            entry["path"] = msg.path
        if msg.diff_hunk:
            entry["diff_hunk"] = msg.diff_hunk[-_MAX_DIFF_HUNK_CHARS:]
        payload_messages.append(entry)

    body: dict[str, Any] = {"messages": payload_messages}
    if existing_lanes:
        cleaned_lanes = sorted({lane.strip().lower() for lane in existing_lanes if lane and lane.strip()})
        if cleaned_lanes:
            body["existing_lanes"] = cleaned_lanes
    if context_messages:
        body["context_only"] = [
            {
                "source_message_id": msg.id,
                "author": msg.author,
                "date": msg.posted_at.date().isoformat(),
                "body": msg.body[:_MAX_CONTEXT_BODY_CHARS],
            }
            for msg in context_messages
        ]
    if source_title and source_title.strip() and any(_message_has_review_context(m) for m in messages):
        body["source_title"] = source_title.strip()
    return json.dumps(body, ensure_ascii=False)


def repair_unverified_quote(
    *,
    source_body: str,
    claim: str,
    bad_quote: str,
    api_key: str,
    model: str,
    api_url: str = GROQ_CHAT_URL,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    client: httpx.Client | None = None,
    usage_out: dict[str, int] | None = None,
    usage_lock: threading.Lock | None = None,
    before_call: Callable[[], None] | None = None,
    pace_lock: threading.Lock | None = None,
) -> tuple[str, int | None, int | None, bool]:
    """Run one quote-repair call targeting source_body and verify the result verbatim."""
    if not source_body.strip():
        return bad_quote, None, None, False
    if before_call is not None:
        if pace_lock is not None:
            with pace_lock:
                before_call()
        else:
            before_call()

    user_prompt = json.dumps(
        {"claim": claim, "previous_quote": bad_quote, "body": source_body},
        ensure_ascii=False,
    )
    content, usage = groq_chat_json(
        api_key=api_key,
        model=model,
        system_prompt=QUOTE_REPAIR_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        api_url=api_url,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        json_schema=QUOTE_REPAIR_SCHEMA,
        schema_name="quote_repair",
        client=client,
    )
    if usage_out is not None:
        if usage_lock is not None:
            with usage_lock:
                accumulate_usage(usage_out, usage)
        else:
            accumulate_usage(usage_out, usage)

    try:
        repaired = _RawQuoteRepair.model_validate_json(content).evidence_quote
    except ValueError:
        return bad_quote, None, None, False

    start, end, verified = verify_evidence_span(source_body, repaired)
    if verified:
        return repaired, start, end, True
    return bad_quote, None, None, False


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
    existing_lanes: Sequence[str] | None = None,
    context_window: int = 0,
    prior_messages: Sequence[StoredMessage] | None = None,
    source_title: str | None = None,
    repair_quotes: bool = False,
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
    if context_window < 0:
        raise ValueError("context_window must be non-negative")
    if not messages:
        return []

    ordered_messages = sorted(messages, key=lambda msg: (msg.posted_at, msg.external_message_id))
    chunks = _chunk_messages(
        ordered_messages,
        max_messages=batch_size,
        max_chars=max_chunk_chars,
    )
    prefix_history: list[StoredMessage] = list(prior_messages) if prior_messages else []
    chunk_contexts: list[list[StoredMessage]] = []
    seen_before: list[StoredMessage] = list(prefix_history)
    for chunk in chunks:
        if context_window > 0 and seen_before:
            chunk_contexts.append(seen_before[-context_window:])
        else:
            chunk_contexts.append([])
        seen_before.extend(chunk)

    pace_lock = threading.Lock()
    usage_lock = threading.Lock()

    def _process_chunk(pair: tuple[list[StoredMessage], list[StoredMessage]]) -> list[CandidateFact]:
        chunk, context_msgs = pair
        chunk_by_id = {msg.id: msg for msg in chunk}
        user_prompt = _build_user_prompt(
            chunk,
            existing_lanes=existing_lanes,
            context_messages=context_msgs or None,
            source_title=source_title,
        )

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
            claim = raw.claim.strip()
            quote = raw.evidence_quote
            start, end, verified = verify_evidence_span(source_msg.body, quote)
            if repair_quotes and not verified and source_msg.body.strip():
                quote, start, end, verified = repair_unverified_quote(
                    source_body=source_msg.body,
                    claim=claim,
                    bad_quote=quote,
                    api_key=api_key,
                    model=model,
                    api_url=api_url,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                    client=client,
                    usage_out=usage_out,
                    usage_lock=usage_lock,
                    before_call=before_call,
                    pace_lock=pace_lock,
                )
            chunk_results.append(
                CandidateFact(
                    source_message_id=raw.source_message_id,
                    claim=claim,
                    lane=raw.lane.strip().lower(),
                    author=source_msg.author,
                    date=source_msg.posted_at.date().isoformat(),
                    evidence_quote=quote,
                    evidence_start=start,
                    evidence_end=end,
                    evidence_verified=verified,
                )
            )
        return chunk_results

    chunk_pairs = list(zip(chunks, chunk_contexts, strict=True))
    if parallel and len(chunk_pairs) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(chunk_pairs))) as executor:
            chunk_outputs = list(executor.map(_process_chunk, chunk_pairs))
    else:
        chunk_outputs = [_process_chunk(pair) for pair in chunk_pairs]

    results: list[CandidateFact] = []
    for chunk_results in chunk_outputs:
        results.extend(chunk_results)
    return deduplicate_intra_message_claims(results)
