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
from app.api.errors import upstream_http_error
from app.api.ingest import get_http_client, open_db
from app.api.serializers import fetch_card_detail, parse_uuid
from app.audit import AuditRow, insert_audit_rows, promote_lone_survivor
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


def _restore_killed_fact(
    conn: psycopg.Connection,
    cur: psycopg.Cursor[Any],
    *,
    victim_id: UUID,
    expected_killer: UUID | None,
    detail: dict[str, Any],
    undone_event_id: str,
    audit_rows: list[AuditRow],
    extra_detail: dict[str, Any] | None = None,
) -> bool:
    """Restore an AI-killed fact, re-forming its prior conflict group if consistent."""
    restore_status = "live"
    restore_group_id: UUID | None = None
    reconflict_survivor_id: UUID | None = None

    prev_gid_raw = detail.get("previous_conflict_group_id")
    prev_gid = parse_uuid(prev_gid_raw) if isinstance(prev_gid_raw, str) else None
    if prev_gid is not None:
        cur.execute(
            """
            SELECT id, status
            FROM facts
            WHERE conflict_group_id = %s
              AND status <> 'dead'
            FOR UPDATE
            """,
            (prev_gid,),
        )
        members = cur.fetchall()
        if members and all(status == "conflict" for _mid, status in members):
            restore_status = "conflict"
            restore_group_id = prev_gid
        elif not members:
            # Check if a lone survivor was auto-promoted when this victim was killed.
            cur.execute(
                """
                SELECT fa.fact_id
                FROM facts_audit fa
                JOIN facts f ON f.id = fa.fact_id
                WHERE fa.event_type = 'promoted'
                  AND fa.actor = 'ai'
                  AND fa.detail->>'previous_conflict_group_id' = %s
                  AND f.status = 'live'
                  AND f.conflict_group_id IS NULL
                ORDER BY fa.created_at DESC, fa.id DESC
                LIMIT 1
                FOR UPDATE OF f
                """,
                (str(prev_gid),),
            )
            promoted_row = cur.fetchone()
            if promoted_row is not None:
                reconflict_survivor_id = promoted_row[0]
                restore_status = "conflict"
                restore_group_id = prev_gid

    if expected_killer is not None:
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
              AND killed_by_fact_id = %s
            """,
            (restore_status, restore_group_id, victim_id, expected_killer),
        )
    else:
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
            (restore_status, restore_group_id, victim_id),
        )
    if cur.rowcount == 0:
        return False

    if reconflict_survivor_id is not None and restore_group_id is not None:
        cur.execute(
            """
            UPDATE facts
            SET status = 'conflict',
                conflict_group_id = %s
            WHERE id = %s
              AND status = 'live'
              AND conflict_group_id IS NULL
            """,
            (restore_group_id, reconflict_survivor_id),
        )
        if cur.rowcount > 0:
            audit_rows.append(
                (
                    reconflict_survivor_id,
                    "undone",
                    "human",
                    json.dumps(
                        {
                            "undone_event_id": undone_event_id,
                            "undone_event_type": "promoted",
                            "restored_conflict_group_id": str(restore_group_id),
                        }
                    ),
                )
            )

    entry_detail: dict[str, Any] = {
        "undone_event_id": undone_event_id,
        "undone_event_type": "killed",
    }
    if extra_detail:
        entry_detail.update(extra_detail)
    audit_rows.append((victim_id, "undone", "human", json.dumps(entry_detail)))
    del conn
    return True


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

        audit_rows: list[AuditRow] = []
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
            insert_audit_rows(conn, card_id, audit_rows)

    if old_status == "conflict" and old_group_id is not None:
        del remaining_ids
        promote_lone_survivor(
            conn,
            card_id=card_id,
            conflict_group_id=old_group_id,
            actor="human",
            trigger_detail={"triggered_by_retract_fact_id": str(parsed_id)},
            has_v3=v3,
        )

    conn.commit()
    return _require_card_detail(conn, card_id)


@router.post("/facts/{fact_id}/edit")
def edit_fact(
    fact_id: str,
    body: EditFactRequest,
    request: Request,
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

    settings = request.app.state.settings
    emb_key = cache_key(claim, settings)
    vec = embedding_cache.get(emb_key)
    computed_new_vec = False

    with open_db(request) as read_conn:
        v3 = has_v3_schema(read_conn)
        with read_conn.cursor() as cur:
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
        if vec is None and v3:
            vec = load_embedding_from_db(read_conn, emb_key)
            if vec is not None:
                embedding_cache.set(emb_key, vec)

    # Call Gemini embedding API with no DB transaction held open.
    if vec is None:
        try:
            vectors = embed_claims([claim], settings=settings, http_client=http_client)
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise upstream_http_error(exc, service="Embedding provider") from exc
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

    with open_db(request) as conn:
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

            # Lock all non-dead members of the conflict group to avoid stranding a lone member.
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
                insert_audit_rows(
                    conn,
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

        audit_rows: list[AuditRow] = []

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

            restored = _restore_killed_fact(
                conn,
                cur,
                victim_id=parsed_id,
                expected_killer=expected_killer,
                detail=detail,
                undone_event_id=str(audit_id),
                audit_rows=audit_rows,
            )
            if not restored:
                conn.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Fact state changed after the AI action and cannot be undone.",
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
                promote_lone_survivor(
                    conn,
                    card_id=card_id,
                    conflict_group_id=conflict_group_id,
                    actor="human",
                    trigger_detail={"triggered_by_undo_fact_id": str(parsed_id)},
                    has_v3=True,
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
                        # Load the AI 'killed' audit detail on the victim to preserve conflict history.
                        cur.execute(
                            """
                            SELECT detail
                            FROM facts_audit
                            WHERE fact_id = %s
                              AND event_type = 'killed'
                              AND actor = 'ai'
                            ORDER BY created_at DESC, id DESC
                            LIMIT 1
                            """,
                            (victim_id,),
                        )
                        victim_audit = cur.fetchone()
                        victim_detail: dict[str, Any] = {}
                        if victim_audit is not None:
                            if isinstance(victim_audit[0], dict):
                                victim_detail = victim_audit[0]
                            elif isinstance(victim_audit[0], str):
                                parsed_vd = json.loads(victim_audit[0])
                                if isinstance(parsed_vd, dict):
                                    victim_detail = parsed_vd
                        _restore_killed_fact(
                            conn,
                            cur,
                            victim_id=victim_id,
                            expected_killer=parsed_id,
                            detail=victim_detail,
                            undone_event_id=str(audit_id),
                            audit_rows=audit_rows,
                            extra_detail={"undone_created_fact_id": str(parsed_id)},
                        )
            elif detail.get("judgment") == "confirm":
                confirmed_raw = detail.get("target_fact_id")
                confirmed_id = (
                    parse_uuid(confirmed_raw) if isinstance(confirmed_raw, str) else None
                )
                if confirmed_id is not None:
                    cur.execute(
                        """
                        UPDATE facts
                        SET confirmed_count = GREATEST(0, confirmed_count - 1)
                        WHERE id = %s
                          AND status IN ('live', 'conflict')
                        """,
                        (confirmed_id,),
                    )
                    if cur.rowcount > 0:
                        audit_rows.append(
                            (
                                confirmed_id,
                                "undone",
                                "human",
                                json.dumps(
                                    {
                                        "undone_event_id": str(audit_id),
                                        "undone_event_type": "confirmed",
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

        insert_audit_rows(conn, card_id, audit_rows)

    conn.commit()
    return _require_card_detail(conn, card_id)
