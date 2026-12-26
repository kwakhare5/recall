from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

_MONTHS = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)


def parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def format_date_label(value: date | datetime) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]}"


def _serialize_card_row(row: tuple[Any, ...]) -> dict[str, Any]:
    card_id, name, subtitle, created_at = row[0], row[1], row[2], row[3]
    newest_fact_claim, newest_fact_date = row[4], row[5]
    newest_src_id, newest_src_title, newest_src_author, newest_src_date, newest_src_body = (
        row[6],
        row[7],
        row[8],
        row[9],
        row[10],
    )

    last_date: date | datetime = newest_fact_date or newest_src_date or created_at
    last_updated = format_date_label(last_date)
    summary = newest_fact_claim or ""

    if newest_src_id is not None:
        quote_text = newest_fact_claim or (newest_src_body[:160] if newest_src_body else "")
        last_quote = {
            "text": quote_text,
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
    nf.date AS newest_fact_date,
    ns.id AS newest_src_id,
    ns.title AS newest_src_title,
    ns.author AS newest_src_author,
    ns.date AS newest_src_date,
    ns.body AS newest_src_body
FROM cards c
LEFT JOIN LATERAL (
    SELECT f.claim, f.date
    FROM facts f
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


def fetch_card_detail(conn: psycopg.Connection, card_id: UUID) -> dict[str, Any] | None:
    card = fetch_card_summary(conn, card_id)
    if card is None:
        return None

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, card_id, kind, title, author, date, url, body
            FROM sources
            WHERE card_id = %s
            ORDER BY date DESC, created_at DESC
            """,
            (card_id,),
        )
        source_rows = cur.fetchall()

        cur.execute(
            """
            SELECT
                id,
                card_id,
                source_id,
                claim,
                lane,
                author,
                date,
                status,
                evidence_quote,
                evidence_verified,
                replaces_fact_id,
                killed_by_fact_id,
                killed_at,
                resolved_by,
                conflict_group_id
            FROM facts
            WHERE card_id = %s
            ORDER BY date DESC, created_at DESC
            """,
            (card_id,),
        )
        fact_rows = cur.fetchall()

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
        facts.append(item)

    return {
        "card": card,
        "sources": sources,
        "facts": facts,
    }
