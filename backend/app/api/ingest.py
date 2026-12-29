from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.cards import get_db
from app.api.serializers import fetch_card_detail, parse_uuid
from app.ingest.github import fetch_github_thread
from app.ingest.service import (
    get_existing_source_messages,
    persist_prepared_ingest,
    prepare_github_ingest,
    prepare_raw_text_ingest,
)
from app.ingest.workflow import build_proposals, commit_accepted_proposals, get_or_embed_claim

router = APIRouter()


def get_http_client() -> httpx.Client | None:
    return None


@contextmanager
def _db_connection(request: Request) -> Iterator[psycopg.Connection]:
    override = request.app.dependency_overrides.get(get_db)
    gen = override() if override is not None else get_db(request)
    try:
        conn = next(gen)
        yield conn
    except BaseException as exc:
        try:
            gen.throw(exc)
        except StopIteration:
            pass
        raise
    else:
        try:
            next(gen)
        except StopIteration:
            pass


class IngestRequest(BaseModel):
    githubUrl: str | None = None
    rawText: str | None = None
    kind: Literal["call_note", "slack", "email"] = "call_note"
    title: str | None = None
    author: str = "you"
    date: str | None = None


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
    accepted: bool = True
    keepBoth: bool = False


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


def _validate_proposal_basics(proposal: CommitProposal) -> None:
    if parse_uuid(proposal.sourceId) is None or parse_uuid(proposal.sourceMessageId) is None:
        raise ValueError("Invalid sourceId or sourceMessageId")
    try:
        date.fromisoformat(proposal.date.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid ISO date: {proposal.date}") from exc
    if not proposal.claim.strip() or not proposal.lane.strip() or not proposal.author.strip():
        raise ValueError("claim, lane, and author are required")


@router.post("/cards/{card_id}/ingest")
def ingest_source(
    card_id: str,
    body: IngestRequest,
    request: Request,
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    parsed_card_id = parse_uuid(card_id)
    if parsed_card_id is None:
        raise HTTPException(status_code=404, detail="Card not found")

    with _db_connection(request) as conn:
        if not _card_exists(conn, parsed_card_id):
            raise HTTPException(status_code=404, detail="Card not found")

    github_url = (body.githubUrl or "").strip()
    raw_text = (body.rawText or "").strip()
    if not github_url and not raw_text:
        raise HTTPException(status_code=400, detail="Provide either githubUrl or rawText")

    settings = request.app.state.settings
    if github_url:
        try:
            thread = fetch_github_thread(
                github_url,
                github_token=settings.github_token,
                client=http_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with _db_connection(request) as conn:
            existing_source_id, existing_title, seen_ids = get_existing_source_messages(
                conn,
                card_id=str(parsed_card_id),
                url=thread.url,
            )

        prepared = prepare_github_ingest(
            thread,
            existing_source_id=existing_source_id,
            existing_title=existing_title,
            seen_external_ids=seen_ids,
        )
    else:
        source_date = _parse_iso_date(body.date, default_today=True)
        posted_at = datetime.combine(source_date, datetime.min.time(), tzinfo=timezone.utc)
        title = (body.title or "").strip() or "pasted note"
        author = body.author.strip() or "you"
        prepared = prepare_raw_text_ingest(
            kind=body.kind,
            title=title,
            author=author,
            posted_at=posted_at,
            body=raw_text,
        )

    if not prepared.new_messages:
        return {
            "sourceId": prepared.source_id,
            "reusedSource": prepared.reused_source,
            "skippedCount": prepared.skipped_count,
            "proposals": [],
        }

    proposals = build_proposals(
        None,
        card_id=parsed_card_id,
        source_id=prepared.source_id,
        source_label=prepared.title,
        new_messages=prepared.new_messages,
        settings=settings,
        http_client=http_client,
        conn_factory=lambda: _db_connection(request),
    )

    temp_to_external = {msg.id: msg.external_message_id for msg in prepared.new_messages}
    with _db_connection(request) as conn:
        actual_source_id, external_to_actual_id = persist_prepared_ingest(
            conn,
            card_id=str(parsed_card_id),
            prepared=prepared,
        )
        conn.commit()

    for item in proposals:
        item["sourceId"] = actual_source_id
        ext_id = temp_to_external.get(item["sourceMessageId"])
        if ext_id is not None and ext_id in external_to_actual_id:
            item["sourceMessageId"] = external_to_actual_id[ext_id]

    return {
        "sourceId": actual_source_id,
        "reusedSource": prepared.reused_source,
        "skippedCount": prepared.skipped_count,
        "proposals": proposals,
    }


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

    with _db_connection(request) as conn:
        if not _card_exists(conn, parsed_card_id):
            raise HTTPException(status_code=404, detail="Card not found")

        accepted = [p for p in body.proposals if p.accepted]
        if not accepted:
            return _require_card_detail(conn, parsed_card_id)

    settings = request.app.state.settings
    try:
        for proposal in accepted:
            _validate_proposal_basics(proposal)
        precomputed_embeddings = [
            get_or_embed_claim(
                card_id=parsed_card_id,
                claim=proposal.claim,
                settings=settings,
                http_client=http_client,
            )
            for proposal in accepted
        ]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with _db_connection(request) as conn:
        try:
            commit_accepted_proposals(
                conn,
                card_id=parsed_card_id,
                proposals=accepted,
                settings=settings,
                http_client=http_client,
                precomputed_embeddings=precomputed_embeddings,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _require_card_detail(conn, parsed_card_id)
