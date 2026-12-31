from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg

AuditRow = tuple[UUID, str, str, str]


def insert_audit_rows(
    conn: psycopg.Connection,
    card_id: UUID,
    rows: list[AuditRow],
) -> None:
    """Append facts_audit rows with monotonic clock_timestamp() ordering."""
    if not rows:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
            SELECT fact_id, %s, event_type, actor, detail::jsonb, clock_timestamp()
            FROM UNNEST(%s::uuid[], %s::text[], %s::text[], %s::text[])
                AS t(fact_id, event_type, actor, detail)
            """,
            (
                card_id,
                [r[0] for r in rows],
                [r[1] for r in rows],
                [r[2] for r in rows],
                [r[3] for r in rows],
            ),
        )


def promote_lone_survivor(
    conn: psycopg.Connection,
    *,
    card_id: UUID,
    conflict_group_id: UUID,
    actor: str,
    trigger_detail: dict[str, Any] | None = None,
    has_v3: bool = False,
) -> UUID | None:
    """Promote the sole remaining non-dead member of a conflict group to live.

    Caller must hold FOR UPDATE locks on the conflict group members.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, status
            FROM facts
            WHERE conflict_group_id = %s
              AND status <> 'dead'
            FOR UPDATE
            """,
            (conflict_group_id,),
        )
        remaining = cur.fetchall()
        if len(remaining) != 1:
            return None
        survivor_id, survivor_status = remaining[0]
        if survivor_status != "conflict":
            return None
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
    if has_v3:
        detail: dict[str, Any] = {"previous_conflict_group_id": str(conflict_group_id)}
        if trigger_detail:
            detail.update(trigger_detail)
        insert_audit_rows(
            conn,
            card_id,
            [(survivor_id, "promoted", actor, json.dumps(detail))],
        )
    return survivor_id
