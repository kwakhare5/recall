from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.cards import get_db
from app.api.errors import upstream_http_error
from app.api.serializers import fetch_card_detail, parse_uuid
from app.db import has_v3_schema
from app.http_retry import UpstreamResponseError
from app.ingest.github import fetch_github_thread, parse_github_url
from app.ingest.service import (
    get_existing_source_state,
    persist_prepared_ingest,
    prepare_github_ingest,
    prepare_raw_text_ingest,
)
from app.ingest.commit import (
    StaleTargetError,
    commit_accepted_proposals,
    validate_proposal_basics,
)
from app.ingest.embedding_cache import (
    EmbeddingCacheKey,
    cache_key,
    embedding_cache,
    load_embedding_from_db,
    save_embedding_to_db,
)
from app.ingest.workflow import build_proposals, embed_claims
from app.observability import record_ingest_run, record_timing_span
from app.security import (
    ProposalTokenInvalidError,
    ProposalTokenMissingError,
    build_proposal_token_claims,
    sign_proposal_token,
    verify_proposal_token,
)

router = APIRouter()
logger = logging.getLogger(__name__)

_STAGE_MESSAGES: dict[str, str] = {
    "fetching": "fetching thread...",
    "extracting": "pulling out facts...",
    "embedding": "matching similar facts...",
    "judging": "checking for changes...",
}


@dataclass(frozen=True)
class _ValidatedIngest:
    card_id: UUID
    github_url: str
    raw_text: str
    canonical_github_url: str | None = None
    source_date: date | None = None


def _emit_stage(
    on_stage: Callable[[str, str], None] | None,
    stage: str,
    message: str | None = None,
) -> None:
    if on_stage is not None:
        on_stage(stage, message or _STAGE_MESSAGES[stage])


def _format_sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def get_http_client(request: Request) -> httpx.Client | None:
    return getattr(request.app.state, "http_client", None)


@contextmanager
def open_db(request: Request) -> Iterator[psycopg.Connection]:
    """Open a short-lived DB connection or honor a FastAPI dependency override."""
    override = request.app.dependency_overrides.get(get_db)
    result: Any = get_db(request) if override is None else override()

    if isinstance(result, Generator):
        try:
            conn = next(result)
            yield conn
        except BaseException as exc:
            try:
                result.throw(exc)
            except StopIteration:
                pass
            raise
        else:
            try:
                next(result)
            except StopIteration:
                pass
    else:
        yield result


class IngestRequest(BaseModel):
    githubUrl: str | None = None
    rawText: str | None = None
    kind: Literal["call_note", "slack", "email"] = "call_note"
    title: str | None = None
    author: str = "you"
    date: str | None = None


MAX_RAW_TEXT_CHARS = 200_000


_upstream_http_error = upstream_http_error


class CommitProposal(BaseModel):
    id: str | None = None
    sourceId: str = Field(min_length=1)
    sourceMessageId: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    author: str = Field(min_length=1)
    date: str = Field(min_length=1)
    evidenceQuote: str
    evidenceStart: int | None = None
    evidenceEnd: int | None = None
    evidenceVerified: bool | None = None
    judgment: Literal["kill", "confirm", "conflict", "unrelated"]
    targetFactId: str | None = None
    reason: str | None = None
    confidence: float | None = None
    accepted: bool = True
    keepBoth: bool = False
    proposalToken: str | None = None


class CommitRequest(BaseModel):
    proposals: list[CommitProposal] = Field(default_factory=list)


def _parse_iso_date(raw: str | None, *, default_today: bool = False) -> date:
    if not raw or not raw.strip():
        if default_today:
            return datetime.now(timezone.utc).date()
        raise HTTPException(status_code=400, detail="Missing ISO date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ISO date: {raw}") from exc


def _card_exists(conn: psycopg.Connection, card_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM cards WHERE id = %s", (card_id,))
        return cur.fetchone() is not None


def _require_card_detail(conn: psycopg.Connection, card_id: UUID) -> dict[str, Any]:
    detail = fetch_card_detail(conn, card_id)
    if detail is None:
        raise HTTPException(status_code=500, detail="Card could not be loaded")
    return detail


def _validate_ingest_request(
    card_id: str,
    body: IngestRequest,
    request: Request,
) -> _ValidatedIngest:
    parsed_card_id = parse_uuid(card_id)
    if parsed_card_id is None:
        raise HTTPException(status_code=404, detail="Card not found")

    with open_db(request) as conn:
        if not _card_exists(conn, parsed_card_id):
            raise HTTPException(status_code=404, detail="Card not found")

    github_url = (body.githubUrl or "").strip()
    raw_text = (body.rawText or "").strip()
    if github_url and raw_text:
        raise HTTPException(
            status_code=400,
            detail="Provide either githubUrl or rawText, not both.",
        )
    if not github_url and not raw_text:
        raise HTTPException(status_code=400, detail="Provide either githubUrl or rawText")
    if len(raw_text) > MAX_RAW_TEXT_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"rawText exceeds maximum length of {MAX_RAW_TEXT_CHARS} characters",
        )

    if github_url:
        try:
            ref = parse_github_url(github_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _ValidatedIngest(
            card_id=parsed_card_id,
            github_url=github_url,
            raw_text="",
            canonical_github_url=ref.canonical_url,
        )

    source_date = _parse_iso_date(body.date, default_today=True)
    return _ValidatedIngest(
        card_id=parsed_card_id,
        github_url="",
        raw_text=raw_text,
        source_date=source_date,
    )


def _execute_ingest(
    validated: _ValidatedIngest,
    body: IngestRequest,
    request: Request,
    http_client: httpx.Client | None,
    *,
    on_stage: Callable[[str, str], None] | None = None,
    llm_ms_out: list[float] | None = None,
) -> dict[str, Any]:
    parsed_card_id = validated.card_id
    settings = request.app.state.settings
    ingest_started = time.perf_counter()
    if validated.github_url:
        assert validated.canonical_github_url is not None
        _emit_stage(on_stage, "fetching", "fetching thread...")

        with open_db(request) as conn:
            existing_state = get_existing_source_state(
                conn,
                card_id=str(parsed_card_id),
                url=validated.canonical_github_url,
            )

        try:
            thread = fetch_github_thread(
                validated.canonical_github_url,
                github_token=settings.github_token,
                client=http_client,
                if_none_match=existing_state.etag,
                since=existing_state.since_iso,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise _upstream_http_error(exc, service="GitHub") from exc

        if thread.not_modified and existing_state.source_id is not None:
            duration_ms = int((time.perf_counter() - ingest_started) * 1000.0)
            with open_db(request) as conn:
                record_ingest_run(
                    conn,
                    card_id=parsed_card_id,
                    source_id=existing_state.source_id,
                    models=[],
                    prompt_tokens=0,
                    completion_tokens=0,
                    duration_ms=duration_ms,
                    facts_extracted=0,
                    facts_verified=0,
                )
                conn.commit()
            return {
                "sourceId": existing_state.source_id,
                "reusedSource": True,
                "notModified": True,
                "skippedCount": len(existing_state.seen_external_ids),
                "editedCount": 0,
                "proposals": [],
            }

        prepared = prepare_github_ingest(
            thread,
            existing_source_id=existing_state.source_id,
            existing_title=existing_state.title,
            seen_external_ids=existing_state.seen_external_ids,
            existing_hashes=existing_state.content_hashes or None,
        )
    else:
        assert validated.source_date is not None
        _emit_stage(on_stage, "fetching", "preparing note...")
        posted_at = datetime.combine(
            validated.source_date, datetime.min.time(), tzinfo=timezone.utc
        )
        title = (body.title or "").strip() or "pasted note"
        author = body.author.strip() or "you"
        prepared = prepare_raw_text_ingest(
            kind=body.kind,
            title=title,
            author=author,
            posted_at=posted_at,
            body=validated.raw_text,
        )

    if not prepared.new_messages:
        duration_ms = int((time.perf_counter() - ingest_started) * 1000.0)
        with open_db(request) as conn:
            actual_noop_source_id: str | None = prepared.source_id if prepared.reused_source else None
            if prepared.reused_source and any(
                val is not None
                for val in (
                    prepared.etag,
                    prepared.pr_merged,
                    prepared.pr_draft,
                    prepared.merged_by,
                    prepared.closed_at,
                )
            ):
                actual_noop_source_id, _ = persist_prepared_ingest(
                    conn,
                    card_id=str(parsed_card_id),
                    prepared=prepared,
                )
            record_ingest_run(
                conn,
                card_id=parsed_card_id,
                source_id=actual_noop_source_id,
                models=[],
                prompt_tokens=0,
                completion_tokens=0,
                duration_ms=duration_ms,
                facts_extracted=0,
                facts_verified=0,
            )
            conn.commit()
        return {
            "sourceId": prepared.source_id,
            "reusedSource": prepared.reused_source,
            "notModified": False,
            "skippedCount": prepared.skipped_count,
            "editedCount": prepared.edited_count,
            "proposals": [],
        }

    stage_callback = (
        (lambda stage: _emit_stage(on_stage, stage)) if on_stage is not None else None
    )
    usage_out: dict[str, int] = {}
    escalated_models: list[str] = []
    llm_started = time.perf_counter()
    try:
        proposals = build_proposals(
            None,
            card_id=parsed_card_id,
            source_id=prepared.source_id,
            source_label=prepared.title,
            new_messages=prepared.new_messages,
            settings=settings,
            http_client=http_client,
            conn_factory=lambda: open_db(request),
            usage_out=usage_out,
            models_used_out=escalated_models,
            source_pr_merged=prepared.pr_merged,
            reused_source=prepared.reused_source,
            on_stage=stage_callback,
        )
    except (httpx.HTTPStatusError, httpx.RequestError, UpstreamResponseError) as exc:
        raise _upstream_http_error(exc, service="AI provider") from exc
    finally:
        llm_ms = (time.perf_counter() - llm_started) * 1000.0
        record_timing_span("llm", llm_ms)
        if llm_ms_out is not None:
            llm_ms_out.append(llm_ms)

    temp_to_external = {msg.id: msg.external_message_id for msg in prepared.new_messages}
    duration_ms = int((time.perf_counter() - ingest_started) * 1000.0)
    models_used = [
        m
        for m in (settings.extraction_model, settings.judgment_model, *escalated_models)
        if m
    ]
    facts_verified = sum(1 for item in proposals if item.get("evidenceVerified"))
    with open_db(request) as conn:
        actual_source_id, external_to_actual_id = persist_prepared_ingest(
            conn,
            card_id=str(parsed_card_id),
            prepared=prepared,
        )
        record_ingest_run(
            conn,
            card_id=parsed_card_id,
            source_id=actual_source_id,
            models=models_used,
            prompt_tokens=usage_out.get("prompt_tokens", 0),
            completion_tokens=usage_out.get("completion_tokens", 0),
            duration_ms=duration_ms,
            facts_extracted=len(proposals),
            facts_verified=facts_verified,
        )
        conn.commit()

    for item in proposals:
        item["sourceId"] = actual_source_id
        ext_id = temp_to_external.get(item["sourceMessageId"])
        if ext_id is not None and ext_id in external_to_actual_id:
            item["sourceMessageId"] = external_to_actual_id[ext_id]
        if settings.proposal_signing_secret:
            claims = build_proposal_token_claims(
                card_id=str(parsed_card_id),
                source_id=item["sourceId"],
                source_message_id=item["sourceMessageId"],
                judgment=item["judgment"],
                target_fact_id=item.get("targetFactId"),
                fact_date=item["date"],
                author=item["author"],
            )
            item["proposalToken"] = sign_proposal_token(
                claims,
                secret=settings.proposal_signing_secret,
                ttl_seconds=settings.proposal_token_ttl_seconds,
            )

    return {
        "sourceId": actual_source_id,
        "reusedSource": prepared.reused_source,
        "notModified": False,
        "skippedCount": prepared.skipped_count,
        "editedCount": prepared.edited_count,
        "proposals": proposals,
    }


@router.post("/cards/{card_id}/ingest")
def ingest_source(
    card_id: str,
    body: IngestRequest,
    request: Request,
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    validated = _validate_ingest_request(card_id, body, request)
    return _execute_ingest(validated, body, request, http_client)


@router.post("/cards/{card_id}/ingest/stream")
def ingest_source_stream(
    card_id: str,
    body: IngestRequest,
    request: Request,
    http_client: httpx.Client | None = Depends(get_http_client),
) -> StreamingResponse:
    validated = _validate_ingest_request(card_id, body, request)
    events: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()

    def _emit(stage: str, message: str) -> None:
        events.put((stage, {"stage": stage, "message": message}))

    def _worker() -> None:
        stream_started = time.perf_counter()
        llm_spans: list[float] = []
        try:
            result = _execute_ingest(
                validated,
                body,
                request,
                http_client,
                on_stage=_emit,
                llm_ms_out=llm_spans,
            )
            timing_payload: dict[str, float] = {
                "totalMs": round((time.perf_counter() - stream_started) * 1000.0, 1),
            }
            if llm_spans:
                timing_payload["llmMs"] = round(sum(llm_spans), 1)
            events.put(("timing", timing_payload))
            events.put(("done", result))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else "Ingest failed."
            events.put(("error", {"status": exc.status_code, "detail": detail}))
        except Exception as exc:
            logger.error("Unhandled error during streaming ingest (%s)", type(exc).__name__)
            events.put(
                (
                    "error",
                    {
                        "status": 500,
                        "detail": "Something went wrong while extracting facts. Try again shortly.",
                    },
                )
            )
        finally:
            events.put(None)

    worker = threading.Thread(target=_worker, name="recall-ingest-stream", daemon=True)
    worker.start()

    def _event_generator() -> Iterator[str]:
        finished = False
        try:
            while True:
                item = events.get()
                if item is None:
                    finished = True
                    break
                event_name, payload = item
                yield _format_sse_event(event_name, payload)
        finally:
            if finished:
                worker.join(timeout=1.0)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/cards/{card_id}/commit")
def commit_proposals(
    card_id: str,
    body: CommitRequest,
    request: Request,
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    parsed_card_id = parse_uuid(card_id)
    if parsed_card_id is None:
        raise HTTPException(status_code=404, detail="Card not found")

    accepted = [p for p in body.proposals if p.accepted]
    rejected_proposal_ids = {p.id for p in body.proposals if not p.accepted and p.id}
    if not accepted:
        with open_db(request) as conn:
            if not _card_exists(conn, parsed_card_id):
                raise HTTPException(status_code=404, detail="Card not found")
            return _require_card_detail(conn, parsed_card_id)

    with open_db(request) as conn:
        if not _card_exists(conn, parsed_card_id):
            raise HTTPException(status_code=404, detail="Card not found")

    settings = request.app.state.settings
    if settings.proposal_signing_secret:
        for proposal in accepted:
            claims = build_proposal_token_claims(
                card_id=str(parsed_card_id),
                source_id=proposal.sourceId,
                source_message_id=proposal.sourceMessageId,
                judgment=proposal.judgment,
                target_fact_id=proposal.targetFactId,
                fact_date=proposal.date,
                author=proposal.author,
            )
            try:
                verify_proposal_token(
                    proposal.proposalToken,
                    expected_claims=claims,
                    secret=settings.proposal_signing_secret,
                )
            except ProposalTokenMissingError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except ProposalTokenInvalidError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc

    try:
        for proposal in accepted:
            validate_proposal_basics(proposal)

        precomputed_embeddings: list[list[float]] = [[] for _ in accepted]
        missing_indices: dict[EmbeddingCacheKey, list[int]] = {}
        missing_claims: dict[EmbeddingCacheKey, str] = {}
        for idx, proposal in enumerate(accepted):
            key = cache_key(proposal.claim, settings)
            cached = embedding_cache.get(key)
            if cached is not None:
                precomputed_embeddings[idx] = cached
            else:
                missing_indices.setdefault(key, []).append(idx)
                missing_claims[key] = proposal.claim.strip()

        v3_schema = False
        if missing_claims:
            with open_db(request) as read_conn:
                v3_schema = has_v3_schema(read_conn)
                if v3_schema:
                    for key in list(missing_claims.keys()):
                        db_vec = load_embedding_from_db(read_conn, key)
                        if db_vec is not None:
                            embedding_cache.set(key, db_vec)
                            for idx in missing_indices[key]:
                                precomputed_embeddings[idx] = db_vec
                            del missing_claims[key]

        if missing_claims:
            keys = list(missing_claims.keys())
            try:
                vectors = embed_claims(
                    [missing_claims[k] for k in keys],
                    settings=settings,
                    http_client=http_client,
                )
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                raise _upstream_http_error(exc, service="Embedding provider") from exc
            for key, vec in zip(keys, vectors, strict=True):
                embedding_cache.set(key, vec)
                for idx in missing_indices[key]:
                    precomputed_embeddings[idx] = vec
            if v3_schema:
                with open_db(request) as write_conn:
                    for key, vec in zip(keys, vectors, strict=True):
                        save_embedding_to_db(write_conn, key, vec)
                    write_conn.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with open_db(request) as conn:
        try:
            commit_accepted_proposals(
                conn,
                card_id=parsed_card_id,
                proposals=accepted,
                settings=settings,
                http_client=http_client,
                precomputed_embeddings=precomputed_embeddings,
                rejected_proposal_ids=rejected_proposal_ids,
            )
        except StaleTargetError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _require_card_detail(conn, parsed_card_id)
