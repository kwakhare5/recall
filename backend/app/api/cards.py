from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app.api.serializers import (
    fetch_all_cards,
    fetch_card_detail,
    fetch_card_live,
    fetch_card_summary,
    parse_uuid,
)
from app.db import connect, has_v3_schema

router = APIRouter()


def get_db(request: Request) -> Iterator[psycopg.Connection]:
    pool: ConnectionPool | None = getattr(request.app.state, "db_pool", None)
    if pool is not None:
        with pool.connection() as conn:
            yield conn
        return
    settings = request.app.state.settings
    with connect(settings.database_url) as conn:
        yield conn


class CreateCardRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    subtitle: str = Field(default="", max_length=400)


class ResolveConflictRequest(BaseModel):
    winnerFactId: str = Field(min_length=1)


@router.get("/cards")
def list_cards(conn: psycopg.Connection = Depends(get_db)) -> list[dict[str, Any]]:
    return fetch_all_cards(conn)


@router.post("/cards", status_code=status.HTTP_201_CREATED)
def create_card(
    body: CreateCardRequest,
    conn: psycopg.Connection = Depends(get_db),
) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Card name cannot be empty")
    subtitle = body.subtitle.strip()

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO cards (name, subtitle)
            VALUES (%s, %s)
            RETURNING id
            """,
            (name, subtitle),
        )
        card_id = cur.fetchone()[0]
    conn.commit()

    card = fetch_card_summary(conn, card_id)
    if card is None:
        raise HTTPException(status_code=500, detail="Created card could not be loaded")
    return card


def _etag_json_response(request: Request, payload: dict[str, Any]) -> Response:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    etag = f'"{hashlib.sha256(body).hexdigest()}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if_none_match = request.headers.get("if-none-match")
    if if_none_match:
        candidates = [token.strip() for token in if_none_match.split(",")]
        if etag in candidates or f"W/{etag}" in candidates or "*" in candidates:
            return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("/cards/{card_id}")
def get_card(
    card_id: str,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
) -> Response:
    parsed_id = parse_uuid(card_id)
    if parsed_id is None:
        raise HTTPException(status_code=404, detail="Card not found")

    detail = fetch_card_detail(conn, parsed_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Card not found")
    return _etag_json_response(request, detail)


@router.get("/cards/{card_id}/live")
def get_card_live(
    card_id: str,
    request: Request,
    lane: str | None = None,
    include_dead: bool = False,
    conn: psycopg.Connection = Depends(get_db),
) -> Response:
    parsed_id = parse_uuid(card_id)
    if parsed_id is None:
        raise HTTPException(status_code=404, detail="Card not found")

    payload = fetch_card_live(conn, parsed_id, lane=lane, include_dead=include_dead)
    if payload is None:
        raise HTTPException(status_code=404, detail="Card not found")
    return _etag_json_response(request, payload)


@router.post("/conflicts/{group_id}/resolve")
def resolve_conflict(
    group_id: str,
    body: ResolveConflictRequest,
    conn: psycopg.Connection = Depends(get_db),
) -> dict[str, Any]:
    parsed_group_id = parse_uuid(group_id)
    if parsed_group_id is None:
        raise HTTPException(status_code=404, detail="Conflict group not found")

    parsed_winner_id = parse_uuid(body.winnerFactId)
    if parsed_winner_id is None:
        raise HTTPException(status_code=400, detail="Invalid winnerFactId")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, card_id, date, status
            FROM facts
            WHERE conflict_group_id = %s
            FOR UPDATE
            """,
            (parsed_group_id,),
        )
        rows = cur.fetchall()

        if not rows:
            raise HTTPException(status_code=404, detail="Conflict group not found")

        if any(row[3] != "conflict" for row in rows):
            raise HTTPException(
                status_code=409,
                detail="Conflict group was already resolved. Refresh the card and try again.",
            )

        by_id = {row[0]: row for row in rows}
        if parsed_winner_id not in by_id:
            raise HTTPException(
                status_code=400,
                detail="winnerFactId does not belong to this conflict group",
            )

        winner_row = by_id[parsed_winner_id]
        card_id = winner_row[1]
        winner_date = winner_row[2]

        cur.execute(
            """
            UPDATE facts
            SET status = 'live',
                conflict_group_id = NULL,
                resolved_by = 'human'
            WHERE id = %s
              AND conflict_group_id = %s
              AND status = 'conflict'
            """,
            (parsed_winner_id, parsed_group_id),
        )
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(
                status_code=409,
                detail="Conflict group was already resolved. Refresh the card and try again.",
            )
        cur.execute(
            """
            UPDATE facts
            SET status = 'dead',
                conflict_group_id = NULL,
                killed_by_fact_id = %s,
                killed_at = now(),
                killed_on_date = %s,
                killed_reason = 'resolved by human',
                resolved_by = 'human'
            WHERE conflict_group_id = %s
              AND id <> %s
              AND status = 'conflict'
            """,
            (parsed_winner_id, winner_date, parsed_group_id, parsed_winner_id),
        )
        if has_v3_schema(conn):
            audit_rows = [
                (
                    parsed_winner_id,
                    "resolved_winner",
                    "human",
                    json.dumps({"conflict_group_id": str(parsed_group_id)}),
                )
            ]
            for row in rows:
                if row[0] != parsed_winner_id:
                    audit_rows.append(
                        (
                            row[0],
                            "killed",
                            "human",
                            json.dumps(
                                {
                                    "killed_by_fact_id": str(parsed_winner_id),
                                    "conflict_group_id": str(parsed_group_id),
                                    "reason": "resolved by human",
                                }
                            ),
                        )
                    )
            cur.execute(
                """
                INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail)
                SELECT fact_id, %s, event_type, actor, detail::jsonb
                FROM UNNEST(%s::uuid[], %s::text[], %s::text[], %s::text[])
                    AS t(fact_id, event_type, actor, detail)
                """,
                (
                    card_id,
                    [r[0] for r in audit_rows],
                    [r[1] for r in audit_rows],
                    [r[2] for r in audit_rows],
                    [r[3] for r in audit_rows],
                ),
            )
    conn.commit()

    detail = fetch_card_detail(conn, card_id)
    if detail is None:
        raise HTTPException(status_code=500, detail="Updated card could not be loaded")
    return detail
