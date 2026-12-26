from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx
import psycopg

from app.ingest.github import IngestedMessage, fetch_github_thread

RawSourceKind = Literal["call_note", "slack", "email"]


@dataclass(frozen=True)
class StoredMessage:
    id: str
    source_id: str
    external_message_id: str
    author: str
    posted_at: datetime
    body: str


@dataclass(frozen=True)
class IngestResult:
    source_id: str
    reused_source: bool
    new_messages: list[StoredMessage]
    skipped_count: int


def ingest_raw_text(
    conn: psycopg.Connection,
    *,
    card_id: str,
    kind: RawSourceKind,
    title: str,
    author: str,
    posted_at: datetime,
    body: str,
) -> IngestResult:
    """Persist pasted raw text as an immutable Source with a single 'raw' message."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sources (card_id, kind, title, author, date, url, body)
            VALUES (%s, %s, %s, %s, %s, NULL, %s)
            RETURNING id
            """,
            (card_id, kind, title, author, posted_at.date(), body),
        )
        source_id = str(cur.fetchone()[0])

        cur.execute(
            """
            INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
            VALUES (%s, 'raw', %s, %s, %s)
            RETURNING id, source_id, external_message_id, author, posted_at, body
            """,
            (source_id, author, posted_at, body),
        )
        row = cur.fetchone()

    message = StoredMessage(
        id=str(row[0]),
        source_id=str(row[1]),
        external_message_id=row[2],
        author=row[3],
        posted_at=row[4],
        body=row[5],
    )
    return IngestResult(
        source_id=source_id,
        reused_source=False,
        new_messages=[message],
        skipped_count=0,
    )


def _insert_new_messages(
    conn: psycopg.Connection,
    source_id: str,
    messages: list[IngestedMessage],
) -> tuple[list[StoredMessage], int]:
    new_messages: list[StoredMessage] = []
    skipped = 0

    with conn.cursor() as cur:
        for msg in messages:
            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (source_id, external_message_id) DO NOTHING
                RETURNING id, source_id, external_message_id, author, posted_at, body
                """,
                (source_id, msg.external_message_id, msg.author, msg.posted_at, msg.body),
            )
            row = cur.fetchone()
            if row is None:
                skipped += 1
            else:
                new_messages.append(
                    StoredMessage(
                        id=str(row[0]),
                        source_id=str(row[1]),
                        external_message_id=row[2],
                        author=row[3],
                        posted_at=row[4],
                        body=row[5],
                    )
                )

    return new_messages, skipped


def ingest_github_url(
    conn: psycopg.Connection,
    *,
    card_id: str,
    url: str,
    github_token: str | None = None,
    client: httpx.Client | None = None,
) -> IngestResult:
    """Fetch a GitHub issue/PR and append only unseen messages under (card_id, url)."""
    thread = fetch_github_thread(url, github_token=github_token, client=client)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id FROM sources
            WHERE card_id = %s AND url = %s
            """,
            (card_id, thread.url),
        )
        existing = cur.fetchone()

        if existing is not None:
            source_id = str(existing[0])
            reused_source = True
        else:
            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    card_id,
                    thread.kind,
                    thread.title,
                    thread.author,
                    thread.date,
                    thread.url,
                    thread.body,
                ),
            )
            source_id = str(cur.fetchone()[0])
            reused_source = False

    new_messages, skipped_count = _insert_new_messages(conn, source_id, thread.messages)
    return IngestResult(
        source_id=source_id,
        reused_source=reused_source,
        new_messages=new_messages,
        skipped_count=skipped_count,
    )
