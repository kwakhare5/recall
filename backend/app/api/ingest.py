from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.cards import get_db
from app.api.serializers import fetch_card_detail, format_date_label, parse_uuid
from app.extract.client import extract_facts
from app.extract.verify import verify_evidence_span
from app.ingest.service import ingest_github_url, ingest_raw_text
from app.judge import embed_text, find_candidate_facts, format_vector, judge_fact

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

    candidates = extract_facts(
        result.new_messages,
        api_key=settings.groq_api_key,
        model=settings.extraction_model,
        client=http_client,
    )

    proposals: list[dict[str, Any]] = []
    for candidate in candidates:
        vec = embed_text(
            candidate.claim,
            api_key=settings.gemini_api_key,
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            client=http_client,
        )
        neighbors = find_candidate_facts(
            conn,
            card_id=str(parsed_card_id),
            embedding=vec,
        )
        judgment = judge_fact(
            claim=candidate.claim,
            author=candidate.author,
            date=candidate.date,
            candidates=neighbors,
            api_key=settings.groq_api_key,
            model=settings.judgment_model,
            client=http_client,
        )

        target_neighbor = next(
            (n for n in neighbors if n.id == judgment.target_fact_id),
            None,
        )
        try:
            date_label = format_date_label(date.fromisoformat(candidate.date))
        except ValueError:
            date_label = candidate.date

        item: dict[str, Any] = {
            "id": str(uuid4()),
            "sourceId": result.source_id,
            "sourceMessageId": candidate.source_message_id,
            "claim": candidate.claim,
            "lane": candidate.lane,
            "author": candidate.author,
            "date": candidate.date,
            "dateLabel": date_label,
            "sourceLabel": source_label,
            "evidenceQuote": candidate.evidence_quote,
            "evidenceStart": candidate.evidence_start,
            "evidenceEnd": candidate.evidence_end,
            "evidenceVerified": candidate.evidence_verified,
            "judgment": judgment.judgment,
            "reason": judgment.reason,
            "accepted": True,
            "keepBoth": False,
        }
        if target_neighbor is not None:
            item["targetFactId"] = target_neighbor.id
            item["targetClaim"] = target_neighbor.claim
            item["targetDateLabel"] = format_date_label(target_neighbor.date)

        proposals.append(item)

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
        detail = fetch_card_detail(conn, parsed_card_id)
        assert detail is not None
        return detail

    settings = request.app.state.settings

    with conn.cursor() as cur:
        for proposal in accepted:
            source_id = parse_uuid(proposal.sourceId)
            message_id = parse_uuid(proposal.sourceMessageId)
            if source_id is None or message_id is None:
                raise HTTPException(status_code=400, detail="Invalid sourceId or sourceMessageId")

            # Fetch immutable stored message body belonging to this Card & Source.
            cur.execute(
                """
                SELECT sm.body
                FROM source_messages sm
                JOIN sources s ON s.id = sm.source_id
                WHERE sm.id = %s
                  AND sm.source_id = %s
                  AND s.card_id = %s
                """,
                (message_id, source_id, parsed_card_id),
            )
            msg_row = cur.fetchone()
            if msg_row is None:
                raise HTTPException(
                    status_code=400,
                    detail="sourceMessageId does not belong to this source and card",
                )

            # Always re-verify Evidence Span server-side against stored body.
            ev_start, ev_end, ev_verified = verify_evidence_span(msg_row[0], proposal.evidenceQuote)
            fact_date = _parse_iso_date(proposal.date)
            claim = proposal.claim.strip()
            lane = proposal.lane.strip().lower()
            author = proposal.author.strip()
            if not claim or not lane or not author:
                raise HTTPException(status_code=400, detail="claim, lane, and author are required")

            target_uuid: UUID | None = None
            target_conflict_group: UUID | None = None
            if proposal.judgment in ("kill", "conflict") and proposal.targetFactId:
                parsed_target = parse_uuid(proposal.targetFactId)
                if parsed_target is None:
                    raise HTTPException(status_code=400, detail="Invalid targetFactId")
                cur.execute(
                    """
                    SELECT id, conflict_group_id
                    FROM facts
                    WHERE id = %s
                      AND card_id = %s
                    """,
                    (parsed_target, parsed_card_id),
                )
                target_row = cur.fetchone()
                if target_row is None:
                    raise HTTPException(
                        status_code=400,
                        detail="targetFactId does not belong to this card",
                    )
                target_uuid = target_row[0]
                target_conflict_group = target_row[1]

            vec = embed_text(
                claim,
                api_key=settings.gemini_api_key,
                model=settings.embedding_model,
                output_dimensionality=settings.embedding_dim,
                client=http_client,
            )

            fact_status = "live"
            replaces_fact_id: UUID | None = None
            conflict_group_id: UUID | None = None
            kill_target = False

            if proposal.judgment == "kill" and not proposal.keepBoth and target_uuid is not None:
                replaces_fact_id = target_uuid
                kill_target = True
            elif proposal.judgment == "conflict" and target_uuid is not None:
                fact_status = "conflict"
                conflict_group_id = target_conflict_group or uuid4()

            cur.execute(
                """
                INSERT INTO facts (
                    card_id,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    embedding
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                RETURNING id
                """,
                (
                    parsed_card_id,
                    source_id,
                    message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    fact_status,
                    proposal.evidenceQuote,
                    ev_start,
                    ev_end,
                    ev_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    format_vector(vec),
                ),
            )
            new_fact_id = cur.fetchone()[0]

            if kill_target and target_uuid is not None:
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'dead',
                        conflict_group_id = NULL,
                        killed_by_fact_id = %s,
                        killed_at = now(),
                        resolved_by = 'ai'
                    WHERE id = %s
                    """,
                    (new_fact_id, target_uuid),
                )
            elif fact_status == "conflict" and target_uuid is not None and conflict_group_id is not None:
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'conflict',
                        conflict_group_id = %s
                    WHERE id = %s
                    """,
                    (conflict_group_id, target_uuid),
                )

    conn.commit()

    detail = fetch_card_detail(conn, parsed_card_id)
    assert detail is not None
    return detail
