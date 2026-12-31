from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import uuid4

import httpx
import psycopg

from app.db import has_v3_schema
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
    path: str | None = None
    diff_hunk: str | None = None
    html_url: str | None = None
    author_association: str | None = None
    review_state: str | None = None
    content_hash: str | None = None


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
    edited_count: int = 0
    etag: str | None = None
    pr_merged: bool | None = None
    pr_draft: bool | None = None
    merged_by: str | None = None
    closed_at: datetime | None = None


@dataclass(frozen=True)
class ExistingSourceState:
    source_id: str | None
    title: str | None
    etag: str | None
    since_iso: str | None
    seen_external_ids: set[str]
    content_hashes: dict[str, str]


def get_existing_source_state(
    conn: psycopg.Connection,
    *,
    card_id: str,
    url: str,
) -> ExistingSourceState:
    """Load existing source metadata, seen message IDs, content hashes, and latest timestamp."""
    v3 = has_v3_schema(conn)
    with conn.cursor() as cur:
        if v3:
            cur.execute(
                """
                SELECT id, title, external_etag
                FROM sources
                WHERE card_id = %s AND url = %s
                """,
                (card_id, url),
            )
        else:
            cur.execute(
                """
                SELECT id, title, NULL
                FROM sources
                WHERE card_id = %s AND url = %s
                """,
                (card_id, url),
            )
        existing = cur.fetchone()
        if existing is None:
            return ExistingSourceState(
                source_id=None,
                title=None,
                etag=None,
                since_iso=None,
                seen_external_ids=set(),
                content_hashes={},
            )

        source_uuid = existing[0]
        source_id = str(source_uuid)
        title = existing[1]
        etag = existing[2]

        if v3:
            cur.execute(
                """
                SELECT external_message_id, content_hash, posted_at
                FROM source_messages
                WHERE source_id = %s
                """,
                (source_uuid,),
            )
        else:
            cur.execute(
                """
                SELECT external_message_id, NULL, posted_at
                FROM source_messages
                WHERE source_id = %s
                """,
                (source_uuid,),
            )

        seen_ids: set[str] = set()
        content_hashes: dict[str, str] = {}
        latest_posted: datetime | None = None
        for ext_id, content_hash, posted_at in cur.fetchall():
            seen_ids.add(ext_id)
            if content_hash is not None:
                content_hashes[ext_id] = content_hash
            if posted_at is not None and (latest_posted is None or posted_at > latest_posted):
                latest_posted = posted_at

    return ExistingSourceState(
        source_id=source_id,
        title=title,
        etag=etag,
        since_iso=latest_posted.isoformat().replace("+00:00", "Z") if latest_posted is not None else None,
        seen_external_ids=seen_ids,
        content_hashes=content_hashes,
    )


def load_recent_source_messages(
    conn: psycopg.Connection,
    *,
    source_id: str,
    limit: int,
) -> list[StoredMessage]:
    """Return the most recent stored messages for a source in chronological order."""
    if limit <= 0:
        return []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, source_id, external_message_id, author, posted_at, body
            FROM source_messages
            WHERE source_id = %s
            ORDER BY posted_at DESC, external_message_id DESC
            LIMIT %s
            """,
            (source_id, limit),
        )
        rows = cur.fetchall()
    messages = [
        StoredMessage(
            id=str(row[0]),
            source_id=str(row[1]),
            external_message_id=row[2],
            author=row[3],
            posted_at=row[4],
            body=row[5],
        )
        for row in rows
    ]
    messages.reverse()
    return messages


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


def detect_edited_messages(
    messages: list[IngestedMessage],
    existing_hashes: dict[str, str],
) -> tuple[list[IngestedMessage], list[IngestedMessage]]:
    """Split fetched GitHub messages into (unseen, edited) using stored content hashes."""
    unseen: list[IngestedMessage] = []
    edited: list[IngestedMessage] = []
    for msg in messages:
        prev_hash = existing_hashes.get(msg.external_message_id)
        if prev_hash is None:
            unseen.append(msg)
        elif msg.content_hash is not None and prev_hash != msg.content_hash:
            edited.append(msg)
    return unseen, edited


def prepare_github_ingest(
    thread: GitHubThread,
    *,
    existing_source_id: str | None,
    existing_title: str | None,
    seen_external_ids: set[str],
    existing_hashes: dict[str, str] | None = None,
) -> PreparedIngest:
    """Build transient StoredMessage objects for unseen or edited GitHub messages without writing to DB.

    Edited messages keep their original row untouched and append a versioned
    '<external_message_id>:edit:<hash8>' row so existing Fact offsets stay valid.
    """
    reused_source = existing_source_id is not None
    source_id = existing_source_id if existing_source_id is not None else str(uuid4())
    title = existing_title if existing_title else thread.title

    sorted_messages = sorted(thread.messages, key=lambda m: (m.posted_at, m.external_message_id))
    new_messages: list[StoredMessage] = []
    skipped = 0
    edited_count = 0

    if existing_hashes:
        unseen_list, edited_list = detect_edited_messages(sorted_messages, existing_hashes)
        unseen_ids = {m.external_message_id for m in unseen_list}
        edited_by_id = {m.external_message_id: m for m in edited_list}
    else:
        unseen_ids = {m.external_message_id for m in sorted_messages if m.external_message_id not in seen_external_ids}
        edited_by_id = {}

    for msg in sorted_messages:
        if msg.external_message_id in seen_external_ids:
            edited_msg = edited_by_id.get(msg.external_message_id)
            if edited_msg is not None and edited_msg.content_hash:
                edit_ext_id = f"{edited_msg.external_message_id}:edit:{edited_msg.content_hash[:8]}"
                if edit_ext_id in seen_external_ids:
                    skipped += 1
                    continue
                edited_count += 1
                new_messages.append(
                    StoredMessage(
                        id=str(uuid4()),
                        source_id=source_id,
                        external_message_id=edit_ext_id,
                        author=edited_msg.author,
                        posted_at=edited_msg.posted_at,
                        body=edited_msg.body,
                        path=edited_msg.path,
                        diff_hunk=edited_msg.diff_hunk,
                        html_url=edited_msg.html_url,
                        author_association=edited_msg.author_association,
                        review_state=edited_msg.review_state,
                        content_hash=edited_msg.content_hash,
                    )
                )
                continue
            skipped += 1
            continue
        if msg.external_message_id not in unseen_ids and existing_hashes:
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
                path=msg.path,
                diff_hunk=msg.diff_hunk,
                html_url=msg.html_url,
                author_association=msg.author_association,
                review_state=msg.review_state,
                content_hash=msg.content_hash,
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
        edited_count=edited_count,
        etag=thread.etag,
        pr_merged=thread.pr_merged,
        pr_draft=thread.pr_draft,
        merged_by=thread.merged_by,
        closed_at=thread.closed_at,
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
    v3 = has_v3_schema(conn)
    with conn.cursor() as cur:
        if prepared.url is not None:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
                (card_id, prepared.url),
            )
        if prepared.reused_source:
            actual_source_id = prepared.source_id
            if v3 and any(
                val is not None
                for val in (
                    prepared.etag,
                    prepared.pr_merged,
                    prepared.pr_draft,
                    prepared.merged_by,
                    prepared.closed_at,
                )
            ):
                cur.execute(
                    """
                    UPDATE sources
                    SET external_etag = COALESCE(%s, external_etag),
                        pr_merged = COALESCE(%s, pr_merged),
                        pr_draft = COALESCE(%s, pr_draft),
                        merged_by = COALESCE(%s, merged_by),
                        closed_at = COALESCE(%s, closed_at)
                    WHERE id = %s
                    """,
                    (
                        prepared.etag,
                        prepared.pr_merged,
                        prepared.pr_draft,
                        prepared.merged_by,
                        prepared.closed_at,
                        actual_source_id,
                    ),
                )
        elif prepared.url is not None:
            if v3:
                cur.execute(
                    """
                    INSERT INTO sources (
                        card_id, kind, title, author, date, url, body,
                        external_etag, pr_merged, pr_draft, merged_by, closed_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        prepared.etag,
                        prepared.pr_merged,
                        prepared.pr_draft,
                        prepared.merged_by,
                        prepared.closed_at,
                    ),
                )
            else:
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

        if prepared.new_messages:
            ext_ids = [msg.external_message_id for msg in prepared.new_messages]
            authors = [msg.author for msg in prepared.new_messages]
            posted_ats = [msg.posted_at for msg in prepared.new_messages]
            bodies = [msg.body for msg in prepared.new_messages]
            if v3:
                html_urls = [msg.html_url for msg in prepared.new_messages]
                author_assocs = [msg.author_association for msg in prepared.new_messages]
                review_states = [msg.review_state for msg in prepared.new_messages]
                diff_contexts = [
                    "\n".join(
                        part
                        for part in (
                            msg.path,
                            msg.diff_hunk[-800:] if msg.diff_hunk else None,
                        )
                        if part
                    )
                    or None
                    for msg in prepared.new_messages
                ]
                content_hashes = [msg.content_hash for msg in prepared.new_messages]
                cur.execute(
                    """
                    INSERT INTO source_messages (
                        source_id, external_message_id, author, posted_at, body,
                        html_url, author_association, review_state, diff_context, content_hash
                    )
                    SELECT %s, ext_id, author, posted_at, body,
                           html_url, author_assoc, review_state, diff_context, content_hash
                    FROM UNNEST(
                        %s::text[], %s::text[], %s::timestamptz[], %s::text[],
                        %s::text[], %s::text[], %s::text[], %s::text[], %s::text[]
                    ) AS t(
                        ext_id, author, posted_at, body,
                        html_url, author_assoc, review_state, diff_context, content_hash
                    )
                    ON CONFLICT (source_id, external_message_id) DO NOTHING
                    RETURNING id, external_message_id
                    """,
                    (
                        actual_source_id,
                        ext_ids,
                        authors,
                        posted_ats,
                        bodies,
                        html_urls,
                        author_assocs,
                        review_states,
                        diff_contexts,
                        content_hashes,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    SELECT %s, ext_id, author, posted_at, body
                    FROM UNNEST(%s::text[], %s::text[], %s::timestamptz[], %s::text[])
                        AS t(ext_id, author, posted_at, body)
                    ON CONFLICT (source_id, external_message_id) DO NOTHING
                    RETURNING id, external_message_id
                    """,
                    (actual_source_id, ext_ids, authors, posted_ats, bodies),
                )
            for msg_id, ext_id in cur.fetchall():
                message_id_map[ext_id] = str(msg_id)

            missing_ext_ids = list(
                dict.fromkeys(ext_id for ext_id in ext_ids if ext_id not in message_id_map)
            )
            if missing_ext_ids:
                cur.execute(
                    """
                    SELECT id, external_message_id
                    FROM source_messages
                    WHERE source_id = %s AND external_message_id = ANY(%s)
                    """,
                    (actual_source_id, missing_ext_ids),
                )
                for msg_id, ext_id in cur.fetchall():
                    message_id_map[ext_id] = str(msg_id)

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
    existing_source_id, existing_title, seen_ids = get_existing_source_messages(
        conn,
        card_id=card_id,
        url=thread.url,
    )
    prepared = prepare_github_ingest(
        thread,
        existing_source_id=existing_source_id,
        existing_title=existing_title,
        seen_external_ids=seen_ids,
    )
    actual_source_id, id_map = persist_prepared_ingest(
        conn,
        card_id=card_id,
        prepared=prepared,
    )
    stored = [
        StoredMessage(
            id=id_map[msg.external_message_id],
            source_id=actual_source_id,
            external_message_id=msg.external_message_id,
            author=msg.author,
            posted_at=msg.posted_at,
            body=msg.body,
            path=msg.path,
            diff_hunk=msg.diff_hunk,
            html_url=msg.html_url,
            author_association=msg.author_association,
            review_state=msg.review_state,
            content_hash=msg.content_hash,
        )
        for msg in prepared.new_messages
    ]
    return IngestResult(
        source_id=actual_source_id,
        reused_source=prepared.reused_source,
        new_messages=stored,
        skipped_count=prepared.skipped_count,
    )
