from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.cards import get_db
from app.api.serializers import fetch_card_detail, parse_uuid
from app.ingest.service import ingest_github_url, ingest_raw_text
from app.ingest.workflow import build_proposals, commit_accepted_proposals

router = APIRouter()


def get_http_client() -> httpx.Client | None:
    return None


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


@router.post("/cards/{card_id}/ingest")
def ingest_source(
    card_id: str,
    body: IngestRequest,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    parsed_card_id = parse_uuid(card_id)
    if parsed_card_id is None or not _card_exists(conn, parsed_card_id):
        raise HTTPException(status_code=404, detail="Card not found")

    github_url = (body.githubUrl or "").strip()
    raw_text = (body.rawText or "").strip()
    if not github_url and not raw_text:
        raise HTTPException(status_code=400, detail="Provide either githubUrl or rawText")

    settings = request.app.state.settings
    if github_url:
        try:
            result = ingest_github_url(
                conn,
                card_id=str(parsed_card_id),
                url=github_url,
                github_token=settings.github_token,
                client=http_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        source_date = _parse_iso_date(body.date, default_today=True)
        posted_at = datetime.combine(source_date, datetime.min.time(), tzinfo=timezone.utc)
        title = (body.title or "").strip() or "pasted note"
        author = body.author.strip() or "you"
        result = ingest_raw_text(
            conn,
            card_id=str(parsed_card_id),
            kind=body.kind,
            title=title,
            author=author,
            posted_at=posted_at,
            body=raw_text,
        )

    conn.commit()

    if not result.new_messages:
        return {
            "sourceId": result.source_id,
            "reusedSource": result.reused_source,
            "skippedCount": result.skipped_count,
            "proposals": [],
        }

    with conn.cursor() as cur:
        cur.execute("SELECT title FROM sources WHERE id = %s", (UUID(result.source_id),))
        row = cur.fetchone()
    source_label = row[0] if row else "source"

    proposals = build_proposals(
        conn,
        card_id=parsed_card_id,
        source_id=result.source_id,
        source_label=source_label,
        new_messages=result.new_messages,
        settings=settings,
        http_client=http_client,
    )

    return {
        "sourceId": result.source_id,
        "reusedSource": result.reused_source,
        "skippedCount": result.skipped_count,
        "proposals": proposals,
    }


@router.post("/cards/{card_id}/commit")
def commit_proposals(
    card_id: str,
    body: CommitRequest,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    parsed_card_id = parse_uuid(card_id)
    if parsed_card_id is None or not _card_exists(conn, parsed_card_id):
        raise HTTPException(status_code=404, detail="Card not found")

    accepted = [p for p in body.proposals if p.accepted]
    if not accepted:
        return _require_card_detail(conn, parsed_card_id)

    try:
        commit_accepted_proposals(
            conn,
            card_id=parsed_card_id,
            proposals=accepted,
            settings=request.app.state.settings,
            http_client=http_client,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return _require_card_detail(conn, parsed_card_id)
