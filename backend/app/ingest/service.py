from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import uuid4

import httpx
import psycopg

from app.ingest.github import GitHubThread, IngestedMessage, fetch_github_thread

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


@dataclass(frozen=True)
class PreparedIngest:
    source_id: str
    reused_source: bool
    kind: str
    title: str
    author: str
    source_date: date
    url: str | None
    body: str
    new_messages: list[StoredMessage]
    skipped_count: int


def get_existing_source_messages(
    conn: psycopg.Connection,
    *,
    card_id: str,
    url: str,
) -> tuple[str | None, str | None, set[str]]:
    """Return (source_id, title, seen_external_message_ids) for an existing GitHub source."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, title
            FROM sources
            WHERE card_id = %s AND url = %s
            """,
            (card_id, url),
        )
        existing = cur.fetchone()
        if existing is None:
            return None, None, set()

        source_id = str(existing[0])
        title = existing[1]
        cur.execute(
            """
            SELECT external_message_id
            FROM source_messages
            WHERE source_id = %s
            """,
            (existing[0],),
        )
        seen_ids = {row[0] for row in cur.fetchall()}
    return source_id, title, seen_ids


def prepare_github_ingest(
    thread: GitHubThread,
    *,
    existing_source_id: str | None,
    existing_title: str | None,
    seen_external_ids: set[str],
) -> PreparedIngest:
    """Build transient StoredMessage objects for unseen GitHub messages without writing to DB."""
    reused_source = existing_source_id is not None
    source_id = existing_source_id if existing_source_id is not None else str(uuid4())
    title = existing_title if existing_title else thread.title

    sorted_messages = sorted(thread.messages, key=lambda m: (m.posted_at, m.external_message_id))
    new_messages: list[StoredMessage] = []
    skipped = 0
    for msg in sorted_messages:
        if msg.external_message_id in seen_external_ids:
            skipped += 1
            continue
        new_messages.append(
            StoredMessage(
                id=str(uuid4()),
                source_id=source_id,
                external_message_id=msg.external_message_id,
                author=msg.author,
                posted_at=msg.posted_at,
                body=msg.body,
            )
        )

    return PreparedIngest(
        source_id=source_id,
        reused_source=reused_source,
        kind=thread.kind,
        title=title,
        author=thread.author,
        source_date=thread.date,
        url=thread.url,
        body=thread.body,
        new_messages=new_messages,
        skipped_count=skipped,
    )


def prepare_raw_text_ingest(
    *,
    kind: RawSourceKind,
    title: str,
    author: str,
    posted_at: datetime,
    body: str,
) -> PreparedIngest:
    """Build a transient StoredMessage for pasted raw text without writing to DB."""
    source_id = str(uuid4())
    message = StoredMessage(
        id=str(uuid4()),
        source_id=source_id,
        external_message_id="raw",
        author=author,
        posted_at=posted_at,
        body=body,
    )
    return PreparedIngest(
        source_id=source_id,
        reused_source=False,
        kind=kind,
        title=title,
        author=author,
        source_date=posted_at.date(),
        url=None,
        body=body,
        new_messages=[message],
        skipped_count=0,
    )


def persist_prepared_ingest(
    conn: psycopg.Connection,
    *,
    card_id: str,
    prepared: PreparedIngest,
) -> tuple[str, dict[str, str]]:
    """Persist a prepared source and its new messages idempotently.

    Returns (actual_source_id, {external_message_id: actual_message_id}).
    """
    message_id_map: dict[str, str] = {}
    with conn.cursor() as cur:
        if prepared.reused_source:
            actual_source_id = prepared.source_id
        elif prepared.url is not None:
            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (card_id, url) WHERE url IS NOT NULL DO NOTHING
                RETURNING id
                """,
                (
                    card_id,
                    prepared.kind,
                    prepared.title,
                    prepared.author,
                    prepared.source_date,
                    prepared.url,
                    prepared.body,
                ),
            )
            inserted = cur.fetchone()
            if inserted is not None:
                actual_source_id = str(inserted[0])
            else:
                cur.execute(
                    "SELECT id FROM sources WHERE card_id = %s AND url = %s",
                    (card_id, prepared.url),
                )
                actual_source_id = str(cur.fetchone()[0])
        else:
            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, %s, %s, %s, %s, NULL, %s)
                RETURNING id
                """,
                (
                    card_id,
                    prepared.kind,
                    prepared.title,
                    prepared.author,
                    prepared.source_date,
                    prepared.body,
                ),
            )
            actual_source_id = str(cur.fetchone()[0])

        for msg in prepared.new_messages:
            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (source_id, external_message_id) DO NOTHING
                RETURNING id
                """,
                (actual_source_id, msg.external_message_id, msg.author, msg.posted_at, msg.body),
            )
            row = cur.fetchone()
            if row is not None:
                message_id_map[msg.external_message_id] = str(row[0])
            else:
                cur.execute(
                    """
                    SELECT id
                    FROM source_messages
                    WHERE source_id = %s AND external_message_id = %s
                    """,
                    (actual_source_id, msg.external_message_id),
                )
                message_id_map[msg.external_message_id] = str(cur.fetchone()[0])

    return actual_source_id, message_id_map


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
    prepared = prepare_raw_text_ingest(
        kind=kind,
        title=title,
        author=author,
        posted_at=posted_at,
        body=body,
    )
    actual_source_id, id_map = persist_prepared_ingest(conn, card_id=card_id, prepared=prepared)
    stored = [
        StoredMessage(
            id=id_map[msg.external_message_id],
            source_id=actual_source_id,
            external_message_id=msg.external_message_id,
            author=msg.author,
            posted_at=msg.posted_at,
            body=msg.body,
        )
        for msg in prepared.new_messages
    ]
    return IngestResult(
        source_id=actual_source_id,
        reused_source=False,
        new_messages=stored,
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
