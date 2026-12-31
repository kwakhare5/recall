from __future__ import annotations

from datetime import date, datetime, timezone
import json
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.cards import get_db
from app.api.ingest import _upstream_http_error, get_http_client
from app.api.serializers import fetch_card_detail, parse_uuid
from app.db import has_v3_schema
from app.ingest.embedding_cache import (
    cache_key,
    embedding_cache,
    load_embedding_from_db,
    save_embedding_to_db,
)
from app.ingest.workflow import embed_claims
from app.judge import format_vector

router = APIRouter()


class KillFactRequest(BaseModel):
    reason: str = Field(default="", max_length=400)


class EditFactRequest(BaseModel):
    claim: str = Field(min_length=1, max_length=1000)
    lane: str | None = Field(default=None, max_length=120)


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _require_card_detail(conn: psycopg.Connection, card_id: UUID) -> dict[str, Any]:
    detail = fetch_card_detail(conn, card_id)
    if detail is None:
        raise HTTPException(status_code=500, detail="Updated card could not be loaded")
    return detail


def _insert_audit_rows(
    cur: psycopg.Cursor[Any],
    card_id: UUID,
    audit_rows: list[tuple[UUID, str, str, str]],
) -> None:
    if not audit_rows:
        return
    cur.execute(
        """
        INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
        SELECT fact_id, %s, event_type, actor, detail::jsonb, clock_timestamp()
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


def _promote_lone_survivor(
    cur: psycopg.Cursor[Any],
    *,
    remaining_ids: list[UUID],
    conflict_group_id: UUID,
    audit_rows: list[tuple[UUID, str, str, str]],
) -> None:
    if len(remaining_ids) != 1:
        return
    survivor_id = remaining_ids[0]
    cur.execute(
        """
        UPDATE facts
        SET status = 'live',
            conflict_group_id = NULL
        WHERE id = %s
          AND status = 'conflict'
        """,
        (survivor_id,),
    )
    if cur.rowcount > 0:
        audit_rows.append(
            (
                survivor_id,
                "promoted",
                "human",
                json.dumps({"previous_conflict_group_id": str(conflict_group_id)}),
            )
        )


@router.post("/facts/{fact_id}/kill")
def kill_fact(
    fact_id: str,
    body: KillFactRequest | None = None,
    conn: psycopg.Connection = Depends(get_db),
) -> dict[str, Any]:
    parsed_id = parse_uuid(fact_id)
    if parsed_id is None:
        raise HTTPException(status_code=404, detail="Fact not found")

    raw_reason = body.reason.strip() if body is not None else ""
    killed_reason = raw_reason or "retracted by human"
    today_utc = _today_utc()
    v3 = has_v3_schema(conn)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, card_id, status, conflict_group_id
            FROM facts
            WHERE id = %s
            FOR UPDATE
            """,
            (parsed_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Fact not found")

        _fact_uuid, card_id, old_status, old_group_id = row
        if old_status == "dead":
            raise HTTPException(
                status_code=409,
                detail="Fact is already dead. Refresh the card and try again.",
            )

        remaining_ids: list[UUID] = []
        if old_status == "conflict" and old_group_id is not None:
            cur.execute(
                """
                SELECT id
                FROM facts
                WHERE conflict_group_id = %s
                  AND status <> 'dead'
                FOR UPDATE
                """,
                (old_group_id,),
            )
            remaining_ids = [r[0] for r in cur.fetchall() if r[0] != parsed_id]

        cur.execute(
            """
            UPDATE facts
            SET status = 'dead',
                conflict_group_id = NULL,
                killed_by_fact_id = NULL,
                killed_at = now(),
                killed_on_date = %s,
                killed_reason = %s,
                resolved_by = 'human'
            WHERE id = %s
              AND status <> 'dead'
            """,
            (today_utc, killed_reason, parsed_id),
        )
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(
                status_code=409,
                detail="Fact is already dead. Refresh the card and try again.",
            )

        audit_rows: list[tuple[UUID, str, str, str]] = []
        if old_status == "conflict" and old_group_id is not None:
            _promote_lone_survivor(
                cur,
                remaining_ids=remaining_ids,
                conflict_group_id=old_group_id,
                audit_rows=audit_rows,
            )

        if v3:
            audit_rows.append(
                (
                    parsed_id,
                    "retracted",
                    "human",
                    json.dumps(
                        {
                            "reason": killed_reason,
                            "previous_status": old_status,
                            "previous_conflict_group_id": (
                                str(old_group_id) if old_group_id is not None else None
                            ),
                        }
                    ),
                )
            )
            _insert_audit_rows(cur, card_id, audit_rows)

    conn.commit()
    return _require_card_detail(conn, card_id)


@router.post("/facts/{fact_id}/edit")
def edit_fact(
    fact_id: str,
    body: EditFactRequest,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    claim = body.claim.strip()
    if not claim:
        raise HTTPException(status_code=400, detail="Claim cannot be empty")

    lane_override = (
        body.lane.strip().lower()
        if body.lane is not None and body.lane.strip()
        else None
    )

    parsed_id = parse_uuid(fact_id)
    if parsed_id is None:
        raise HTTPException(status_code=404, detail="Fact not found")

    v3 = has_v3_schema(conn)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT status
            FROM facts
            WHERE id = %s
            """,
            (parsed_id,),
        )
        initial_row = cur.fetchone()
        if initial_row is None:
            raise HTTPException(status_code=404, detail="Fact not found")
        if initial_row[0] == "dead":
            raise HTTPException(
                status_code=409,
                detail="Cannot edit a dead fact. Refresh the card and try again.",
            )

    settings = request.app.state.settings
    emb_key = cache_key(claim, settings)
    vec = embedding_cache.get(emb_key)
    computed_new_vec = False
    if vec is None and v3:
        vec = load_embedding_from_db(conn, emb_key)
        if vec is not None:
            embedding_cache.set(emb_key, vec)
    if vec is None:
        try:
            vectors = embed_claims([claim], settings=settings, http_client=http_client)
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise _upstream_http_error(exc, service="Embedding provider") from exc
        if not vectors:
            raise HTTPException(
                status_code=502,
                detail="Embedding provider returned an empty response.",
            )
        vec = vectors[0]
        embedding_cache.set(emb_key, vec)
        computed_new_vec = True

    today_utc = _today_utc()
    new_id = uuid4()
    vec_literal = format_vector(vec)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                card_id,
                source_id,
                source_message_id,
                lane,
                author,
                date,
                status,
                evidence_quote,
                evidence_start,
                evidence_end,
                evidence_verified,
                conflict_group_id
            FROM facts
            WHERE id = %s
            FOR UPDATE
            """,
            (parsed_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Fact not found")

        (
            card_id,
            source_id,
            source_message_id,
            old_lane,
            author,
            fact_date,
            old_status,
            evidence_quote,
            evidence_start,
            evidence_end,
            evidence_verified,
            old_group_id,
        ) = row

        if old_status == "dead":
            raise HTTPException(
                status_code=409,
                detail="Fact was already killed. Refresh the card and try again.",
            )

        if v3 and computed_new_vec:
            save_embedding_to_db(conn, emb_key, vec)

        new_lane = lane_override if lane_override is not None else old_lane

        if v3:
            cur.execute(
                """
                INSERT INTO facts (
                    id,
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
                    embedding_model,
                    embedding_dim,
                    embedding
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector
                )
                """,
                (
                    new_id,
                    card_id,
                    source_id,
                    source_message_id,
                    claim,
                    new_lane,
                    author,
                    fact_date,
                    old_status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    parsed_id,
                    old_group_id,
                    settings.embedding_model,
                    settings.embedding_dim,
                    vec_literal,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO facts (
                    id,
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
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector
                )
                """,
                (
                    new_id,
                    card_id,
                    source_id,
                    source_message_id,
                    claim,
                    new_lane,
                    author,
                    fact_date,
                    old_status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    parsed_id,
                    old_group_id,
                    vec_literal,
                ),
            )

        cur.execute(
            """
            UPDATE facts
            SET status = 'dead',
                conflict_group_id = NULL,
                killed_by_fact_id = %s,
                killed_at = now(),
                killed_on_date = %s,
                killed_reason = 'edited by human',
                resolved_by = 'human'
            WHERE id = %s
              AND status <> 'dead'
            """,
            (new_id, today_utc, parsed_id),
        )
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(
                status_code=409,
                detail="Fact was already killed. Refresh the card and try again.",
            )

        if v3:
            _insert_audit_rows(
                cur,
                card_id,
                [
                    (
                        new_id,
                        "created",
                        "human",
                        json.dumps({"edited_from_fact_id": str(parsed_id)}),
                    ),
                    (
                        parsed_id,
                        "killed",
                        "human",
                        json.dumps(
                            {
                                "killed_by_fact_id": str(new_id),
                                "reason": "edited by human",
                                "previous_status": old_status,
                                "previous_conflict_group_id": (
                                    str(old_group_id) if old_group_id is not None else None
                                ),
                            }
                        ),
                    ),
                ],
            )

    conn.commit()
    return _require_card_detail(conn, card_id)


@router.post("/facts/{fact_id}/undo")
def undo_fact(
    fact_id: str,
    conn: psycopg.Connection = Depends(get_db),
) -> dict[str, Any]:
    parsed_id = parse_uuid(fact_id)
    if parsed_id is None:
        raise HTTPException(status_code=404, detail="Fact not found")

    if not has_v3_schema(conn):
        raise HTTPException(status_code=409, detail="Undo history is unavailable")

    today_utc = _today_utc()

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, card_id, status, conflict_group_id, killed_by_fact_id
            FROM facts
            WHERE id = %s
            FOR UPDATE
            """,
            (parsed_id,),
        )
        fact_row = cur.fetchone()
        if fact_row is None:
            raise HTTPException(status_code=404, detail="Fact not found")

        _fact_uuid, card_id, fact_status, conflict_group_id, killed_by_fact_id = fact_row

        cur.execute(
            """
            SELECT id, event_type, actor, detail
            FROM facts_audit
            WHERE fact_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (parsed_id,),
        )
        audit_row = cur.fetchone()
        if audit_row is None:
            raise HTTPException(
                status_code=409,
                detail="No undoable AI action found for this fact.",
            )

        audit_id, event_type, actor, raw_detail = audit_row
        if actor != "ai" or event_type not in ("killed", "created"):
            raise HTTPException(
                status_code=409,
                detail="Only the latest AI action on a fact can be undone.",
            )

        if isinstance(raw_detail, dict):
            detail: dict[str, Any] = raw_detail
        elif isinstance(raw_detail, str):
            parsed_detail = json.loads(raw_detail)
            detail = parsed_detail if isinstance(parsed_detail, dict) else {}
        else:
            detail = {}

        audit_rows: list[tuple[UUID, str, str, str]] = []

        if event_type == "killed":
            expected_killer_raw = detail.get("killed_by_fact_id")
            expected_killer = (
                parse_uuid(expected_killer_raw)
                if isinstance(expected_killer_raw, str)
                else None
            )
            if (
                fact_status != "dead"
                or expected_killer is None
                or killed_by_fact_id != expected_killer
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Fact state changed after the AI action and cannot be undone.",
                )

            restore_status = "live"
            restore_group_id: UUID | None = None
            prev_gid_raw = detail.get("previous_conflict_group_id")
            if isinstance(prev_gid_raw, str):
                prev_gid = parse_uuid(prev_gid_raw)
                if prev_gid is not None:
                    cur.execute(
                        """
                        SELECT status
                        FROM facts
                        WHERE conflict_group_id = %s
                          AND status <> 'dead'
                        FOR UPDATE
                        """,
                        (prev_gid,),
                    )
                    member_statuses = [r[0] for r in cur.fetchall()]
                    if member_statuses and all(s == "conflict" for s in member_statuses):
                        restore_status = "conflict"
                        restore_group_id = prev_gid

            cur.execute(
                """
                UPDATE facts
                SET status = %s,
                    conflict_group_id = %s,
                    killed_by_fact_id = NULL,
                    killed_at = NULL,
                    killed_on_date = NULL,
                    killed_reason = NULL,
                    resolved_by = NULL
                WHERE id = %s
                  AND status = 'dead'
                """,
                (restore_status, restore_group_id, parsed_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Fact state changed after the AI action and cannot be undone.",
                )

            audit_rows.append(
                (
                    parsed_id,
                    "undone",
                    "human",
                    json.dumps(
                        {
                            "undone_event_id": str(audit_id),
                            "undone_event_type": "killed",
                        }
                    ),
                )
            )
        else:
            if fact_status not in ("live", "conflict"):
                raise HTTPException(
                    status_code=409,
                    detail="Fact state changed after the AI action and cannot be undone.",
                )

            cur.execute(
                """
                SELECT 1
                FROM facts
                WHERE replaces_fact_id = %s
                LIMIT 1
                """,
                (parsed_id,),
            )
            if cur.fetchone() is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Another fact replaced this fact, so it cannot be undone.",
                )

            remaining_ids: list[UUID] = []
            if fact_status == "conflict" and conflict_group_id is not None:
                cur.execute(
                    """
                    SELECT id
                    FROM facts
                    WHERE conflict_group_id = %s
                      AND status <> 'dead'
                    FOR UPDATE
                    """,
                    (conflict_group_id,),
                )
                remaining_ids = [r[0] for r in cur.fetchall() if r[0] != parsed_id]

            # ADR 0001: never delete facts; mark undone AI-created fact dead.
            cur.execute(
                """
                UPDATE facts
                SET status = 'dead',
                    conflict_group_id = NULL,
                    killed_by_fact_id = NULL,
                    killed_at = now(),
                    killed_on_date = %s,
                    killed_reason = 'undone by human',
                    resolved_by = 'human'
                WHERE id = %s
                  AND status IN ('live', 'conflict')
                """,
                (today_utc, parsed_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Fact state changed after the AI action and cannot be undone.",
                )

            if fact_status == "conflict" and conflict_group_id is not None:
                _promote_lone_survivor(
                    cur,
                    remaining_ids=remaining_ids,
                    conflict_group_id=conflict_group_id,
                    audit_rows=audit_rows,
                )

            if detail.get("judgment") == "kill":
                victim_raw = detail.get("target_fact_id")
                victim_id = (
                    parse_uuid(victim_raw) if isinstance(victim_raw, str) else None
                )
                if victim_id is not None:
                    cur.execute(
                        """
                        SELECT status, killed_by_fact_id
                        FROM facts
                        WHERE id = %s
                        FOR UPDATE
                        """,
                        (victim_id,),
                    )
                    victim_row = cur.fetchone()
                    if (
                        victim_row is not None
                        and victim_row[0] == "dead"
                        and victim_row[1] == parsed_id
                    ):
                        cur.execute(
                            """
                            UPDATE facts
                            SET status = 'live',
                                conflict_group_id = NULL,
                                killed_by_fact_id = NULL,
                                killed_at = NULL,
                                killed_on_date = NULL,
                                killed_reason = NULL,
                                resolved_by = NULL
                            WHERE id = %s
                              AND status = 'dead'
                              AND killed_by_fact_id = %s
                            """,
                            (victim_id, parsed_id),
                        )
                        if cur.rowcount > 0:
                            audit_rows.append(
                                (
                                    victim_id,
                                    "undone",
                                    "human",
                                    json.dumps(
                                        {
                                            "undone_event_id": str(audit_id),
                                            "undone_event_type": "killed",
                                            "undone_created_fact_id": str(parsed_id),
                                        }
                                    ),
                                )
                            )

            audit_rows.append(
                (
                    parsed_id,
                    "undone",
                    "human",
                    json.dumps(
                        {
                            "undone_event_id": str(audit_id),
                            "undone_event_type": "created",
                        }
                    ),
                )
            )

        _insert_audit_rows(cur, card_id, audit_rows)

    conn.commit()
    return _require_card_detail(conn, card_id)
