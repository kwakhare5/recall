from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from app.db import has_v3_schema
from app.formatting import format_date_label, parse_uuid

__all__ = [
    "derive_github_message_url",
    "fetch_all_cards",
    "fetch_card_detail",
    "fetch_card_live",
    "fetch_card_summary",
    "format_date_label",
    "parse_uuid",
]


def _serialize_card_row(row: tuple[Any, ...]) -> dict[str, Any]:
    card_id, name, subtitle, created_at = row[0], row[1], row[2], row[3]
    (
        newest_fact_claim,
        newest_fact_author,
        newest_fact_date,
        newest_fact_src_id,
        newest_fact_src_title,
    ) = (row[4], row[5], row[6], row[7], row[8])
    newest_src_id, newest_src_title, newest_src_author, newest_src_date, newest_src_body = (
        row[9],
        row[10],
        row[11],
        row[12],
        row[13],
    )

    last_date: date | datetime = newest_fact_date or newest_src_date or created_at
    last_updated = format_date_label(last_date)
    summary = newest_fact_claim or ""

    if newest_fact_claim is not None and newest_fact_src_id is not None:
        last_quote = {
            "text": newest_fact_claim,
            "author": newest_fact_author or "",
            "sourceId": str(newest_fact_src_id),
            "sourceLabel": newest_fact_src_title or "",
            "dateLabel": format_date_label(newest_fact_date or created_at),
        }
    elif newest_src_id is not None:
        last_quote = {
            "text": newest_src_body[:160] if newest_src_body else "",
            "author": newest_src_author or "",
            "sourceId": str(newest_src_id),
            "sourceLabel": newest_src_title or "",
            "dateLabel": format_date_label(newest_src_date or created_at),
        }
    else:
        last_quote = {
            "text": "",
            "author": "",
            "sourceId": "",
            "sourceLabel": "",
            "dateLabel": last_updated,
        }

    return {
        "id": str(card_id),
        "name": name,
        "subtitle": subtitle,
        "summary": summary,
        "lastUpdated": last_updated,
        "lastQuote": last_quote,
    }


_CARD_SUMMARY_SELECT = """
SELECT
    c.id,
    c.name,
    c.subtitle,
    c.created_at,
    nf.claim AS newest_fact_claim,
    nf.author AS newest_fact_author,
    nf.date AS newest_fact_date,
    nf.source_id AS newest_fact_src_id,
    nf.source_title AS newest_fact_src_title,
    ns.id AS newest_src_id,
    ns.title AS newest_src_title,
    ns.author AS newest_src_author,
    ns.date AS newest_src_date,
    ns.body AS newest_src_body
FROM cards c
LEFT JOIN LATERAL (
    SELECT f.claim, f.author, f.date, f.source_id, fs.title AS source_title
    FROM facts f
    JOIN sources fs ON fs.id = f.source_id
    WHERE f.card_id = c.id
    ORDER BY f.date DESC, f.created_at DESC
    LIMIT 1
) nf ON true
LEFT JOIN LATERAL (
    SELECT s.id, s.title, s.author, s.date, s.body
    FROM sources s
    WHERE s.card_id = c.id
    ORDER BY s.date DESC, s.created_at DESC
    LIMIT 1
) ns ON true
"""


def fetch_all_cards(conn: psycopg.Connection) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            _CARD_SUMMARY_SELECT
            + " ORDER BY COALESCE(nf.date, ns.date, c.created_at::date) DESC, c.created_at DESC"
        )
        rows = cur.fetchall()
    return [_serialize_card_row(row) for row in rows]


def fetch_card_summary(conn: psycopg.Connection, card_id: UUID) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(_CARD_SUMMARY_SELECT + " WHERE c.id = %s", (card_id,))
        row = cur.fetchone()
    if row is None:
        return None
    return _serialize_card_row(row)


def _derive_github_message_url(source_url: str | None, external_message_id: str | None) -> str | None:
    if not source_url or not external_message_id:
        return None
    base = source_url.rstrip("/")
    if external_message_id.startswith("comment:"):
        msg_id = external_message_id.split(":", 1)[1]
        return f"{base}#issuecomment-{msg_id}" if msg_id else base
    if external_message_id.startswith("review:"):
        msg_id = external_message_id.split(":", 1)[1]
        return f"{base}#pullrequestreview-{msg_id}" if msg_id else base
    if external_message_id.startswith("review_comment:"):
        msg_id = external_message_id.split(":", 1)[1]
        return f"{base}#discussion_r{msg_id}" if msg_id else base
    if external_message_id.startswith("issue:"):
        return base
    return None


derive_github_message_url = _derive_github_message_url


def fetch_card_detail(conn: psycopg.Connection, card_id: UUID) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                c.id,
                c.name,
                c.subtitle,
                c.created_at,
                s.id,
                s.card_id,
                s.kind,
                s.title,
                s.author,
                s.date,
                s.url,
                s.body
            FROM cards c
            LEFT JOIN sources s ON s.card_id = c.id
            WHERE c.id = %s
            ORDER BY s.date DESC NULLS LAST, s.created_at DESC NULLS LAST
            """,
            (card_id,),
        )
        card_source_rows = cur.fetchall()
        if not card_source_rows:
            return None

        card_row = card_source_rows[0]
        c_id, c_name, c_subtitle, c_created_at = card_row[0], card_row[1], card_row[2], card_row[3]
        source_rows = [row[4:] for row in card_source_rows if row[4] is not None]

        cur.execute(
            """
            SELECT
                f.id,
                f.card_id,
                f.source_id,
                f.claim,
                f.lane,
                f.author,
                f.date,
                f.status,
                f.evidence_quote,
                f.evidence_verified,
                f.replaces_fact_id,
                f.killed_by_fact_id,
                f.killed_at,
                f.resolved_by,
                f.conflict_group_id,
                f.killed_reason,
                f.killed_on_date,
                f.evidence_start,
                f.evidence_end,
                sm.body,
                sm.author,
                sm.posted_at,
                sm.external_message_id
            FROM facts f
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.card_id = %s
            ORDER BY f.date DESC, f.created_at DESC
            """,
            (card_id,),
        )
        fact_rows = cur.fetchall()

        latest_audit_by_fact: dict[UUID, tuple[str, str]] = {}
        if fact_rows and has_v3_schema(conn):
            cur.execute(
                """
                SELECT DISTINCT ON (fact_id) fact_id, event_type, actor
                FROM facts_audit
                WHERE card_id = %s
                ORDER BY fact_id, created_at DESC, id DESC
                """,
                (card_id,),
            )
            for audit_fact_id, event_type, actor in cur.fetchall():
                latest_audit_by_fact[audit_fact_id] = (str(event_type), str(actor))

    replaced_fact_ids: set[UUID] = {
        row[10] for row in fact_rows if row[10] is not None
    }
    source_titles = {row[0]: row[3] for row in source_rows}
    source_urls = {row[0]: row[6] for row in source_rows}
    newest_fact = fact_rows[0] if fact_rows else None
    newest_src = source_rows[0] if source_rows else None
    summary_tuple: tuple[Any, ...] = (
        c_id,
        c_name,
        c_subtitle,
        c_created_at,
        newest_fact[3] if newest_fact is not None else None,
        newest_fact[5] if newest_fact is not None else None,
        newest_fact[6] if newest_fact is not None else None,
        newest_fact[2] if newest_fact is not None else None,
        source_titles.get(newest_fact[2], "") if newest_fact is not None else None,
        newest_src[0] if newest_src is not None else None,
        newest_src[3] if newest_src is not None else None,
        newest_src[4] if newest_src is not None else None,
        newest_src[5] if newest_src is not None else None,
        newest_src[7] if newest_src is not None else None,
    )
    card = _serialize_card_row(summary_tuple)

    sources = [
        {
            "id": str(row[0]),
            "cardId": str(row[1]),
            "kind": row[2],
            "title": row[3],
            "author": row[4],
            "date": row[5].isoformat(),
            "dateLabel": format_date_label(row[5]),
            "url": row[6],
            "body": row[7],
        }
        for row in source_rows
    ]

    facts: list[dict[str, Any]] = []
    for row in fact_rows:
        item: dict[str, Any] = {
            "id": str(row[0]),
            "cardId": str(row[1]),
            "sourceId": str(row[2]),
            "claim": row[3],
            "lane": row[4],
            "author": row[5],
            "date": row[6].isoformat(),
            "dateLabel": format_date_label(row[6]),
            "status": row[7],
            "evidenceQuote": row[8],
            "evidenceVerified": bool(row[9]),
        }
        if row[10] is not None:
            item["replacesFactId"] = str(row[10])
        if row[11] is not None:
            item["killedByFactId"] = str(row[11])
        if row[12] is not None:
            item["killedDateLabel"] = format_date_label(row[12])
        if row[13] is not None:
            item["resolvedBy"] = row[13]
        if row[14] is not None:
            item["conflictGroupId"] = str(row[14])
        if row[15] is not None:
            item["killedReason"] = row[15]
        if row[16] is not None:
            item["killedOnDate"] = row[16].isoformat()
        if row[17] is not None:
            item["evidenceStart"] = int(row[17])
        if row[18] is not None:
            item["evidenceEnd"] = int(row[18])
        if row[19] is not None:
            item["messageBody"] = row[19]
        if row[20] is not None:
            item["messageAuthor"] = row[20]
        if row[21] is not None:
            item["messageDate"] = row[21].date().isoformat()
            item["messageDateLabel"] = format_date_label(row[21])
        message_url = _derive_github_message_url(source_urls.get(row[2]), row[22])
        if message_url is not None:
            item["messageUrl"] = message_url
        latest_audit = latest_audit_by_fact.get(row[0])
        can_undo = False
        if latest_audit is not None:
            event_type, actor = latest_audit
            if actor == "ai" and event_type == "killed" and row[7] == "dead":
                can_undo = True
            elif (
                actor == "ai"
                and event_type == "created"
                and row[7] in ("live", "conflict")
                and row[0] not in replaced_fact_ids
            ):
                can_undo = True
        item["canUndo"] = can_undo
        facts.append(item)

    return {
        "card": card,
        "sources": sources,
        "facts": facts,
    }


def _serialize_live_fact_row(row: tuple[Any, ...]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": str(row[0]),
        "claim": row[1],
        "lane": row[2],
        "author": row[3],
        "date": row[4].isoformat(),
        "dateLabel": format_date_label(row[4]),
        "sourceId": str(row[5]),
        "sourceUrl": row[6],
        "evidenceQuote": row[7],
        "evidenceVerified": bool(row[8]),
    }
    if row[9] is not None:
        item["replacesFactId"] = str(row[9])
    return item


def fetch_card_live(
    conn: psycopg.Connection,
    card_id: UUID,
    *,
    lane: str | None = None,
    include_dead: bool = False,
) -> dict[str, Any] | None:
    card = fetch_card_summary(conn, card_id)
    if card is None:
        return None

    lane_filter = lane.strip().lower() if lane is not None else None
    if lane_filter == "":
        lane_filter = None

    statuses = ["live", "conflict"]
    if include_dead:
        statuses.append("dead")

    params: list[Any] = [card_id, statuses]
    lane_clause = ""
    if lane_filter is not None:
        lane_clause = " AND f.lane = %s"
        params.append(lane_filter)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT
                f.id,
                f.claim,
                f.lane,
                f.author,
                f.date,
                f.source_id,
                s.url,
                f.evidence_quote,
                f.evidence_verified,
                f.replaces_fact_id,
                f.status,
                f.conflict_group_id,
                f.killed_by_fact_id,
                f.killed_at,
                f.killed_reason,
                f.killed_on_date
            FROM facts f
            JOIN sources s ON s.id = f.source_id
            WHERE f.card_id = %s
              AND f.status = ANY(%s)
              {lane_clause}
            ORDER BY f.date DESC, f.created_at DESC
            """,
            params,
        )
        rows = cur.fetchall()

    live: list[dict[str, Any]] = []
    conflict_groups: dict[str, list[dict[str, Any]]] = {}
    dead: list[dict[str, Any]] = []

    for row in rows:
        item = _serialize_live_fact_row(row)
        status_value = row[10]
        if status_value == "live":
            live.append(item)
        elif status_value == "conflict":
            group_key = str(row[11]) if row[11] is not None else item["id"]
            conflict_groups.setdefault(group_key, []).append(item)
        elif status_value == "dead" and include_dead:
            if row[12] is not None:
                item["killedByFactId"] = str(row[12])
            if row[13] is not None:
                item["killedDateLabel"] = format_date_label(row[13])
            if row[14] is not None:
                item["killedReason"] = row[14]
            if row[15] is not None:
                item["killedOnDate"] = row[15].isoformat()
            dead.append(item)

    result: dict[str, Any] = {
        "cardId": card["id"],
        "name": card["name"],
        "lastUpdated": card["lastUpdated"],
        "live": live,
        "conflicts": [
            {"conflictGroupId": group_id, "facts": group_facts}
            for group_id, group_facts in conflict_groups.items()
        ],
    }
    if include_dead:
        result["dead"] = dead
    return result
