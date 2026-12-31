from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from app.judge.embeddings import format_vector

DEFAULT_TOP_K = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.65

_MESSAGE_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("issue:", "issue"),
    ("comment:", "comment"),
    ("review_comment:", "review_comment"),
    ("review:", "review"),
)

_PGVECTOR_VERSION_CACHE: dict[str, tuple[int, ...] | None] = {}
_PGVECTOR_CACHE_LOCK = threading.Lock()
_FAKE_DB_GUARD_ERRORS = (AttributeError, AssertionError, KeyError, NotImplementedError, TypeError)


def reset_hnsw_guard_cache() -> None:
    """Clear the cached Postgres pgvector versions (for tests)."""
    with _PGVECTOR_CACHE_LOCK:
        _PGVECTOR_VERSION_CACHE.clear()


def _parse_pgvector_version(raw: object) -> tuple[int, ...] | None:
    if not isinstance(raw, str):
        return None
    parts: list[int] = []
    for segment in raw.strip().split("."):
        match = re.match(r"(\d+)", segment.strip())
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def _connection_cache_key(conn: Any) -> str | None:
    info = getattr(conn, "info", None)
    if info is None:
        return None
    dsn = getattr(info, "dsn", None)
    if isinstance(dsn, str) and dsn.strip():
        return dsn.strip()
    return None


def _apply_hnsw_guard(conn: psycopg.Connection) -> None:
    """Tune filtered HNSW recall for the current transaction based on pgvector version."""
    if getattr(conn, "autocommit", False):
        return
    info = getattr(conn, "info", None)
    if info is not None and getattr(info, "transaction_status", None) == TransactionStatus.INERROR:
        return

    is_real_conn = isinstance(conn, psycopg.Connection)
    cache_key = _connection_cache_key(conn)
    version: tuple[int, ...] | None = None
    cached = False

    if cache_key is not None:
        with _PGVECTOR_CACHE_LOCK:
            if cache_key in _PGVECTOR_VERSION_CACHE:
                version = _PGVECTOR_VERSION_CACHE[cache_key]
                cached = True

    if not cached:
        try:
            with conn.cursor() as cur:
                fetchone = getattr(cur, "fetchone", None)
                if fetchone is None:
                    return
                cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                row = fetchone()
            version = _parse_pgvector_version(row[0]) if row else None
        except _FAKE_DB_GUARD_ERRORS:
            if is_real_conn:
                raise
            return

        if cache_key is not None:
            with _PGVECTOR_CACHE_LOCK:
                _PGVECTOR_VERSION_CACHE[cache_key] = version

    if version is None:
        return

    try:
        with conn.cursor() as cur:
            if version >= (0, 8):
                cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            else:
                cur.execute("SET LOCAL hnsw.ef_search = 100")
    except _FAKE_DB_GUARD_ERRORS:
        if is_real_conn:
            raise
        return


def derive_message_kind(external_message_id: str | None) -> str:
    """Map a source_messages.external_message_id prefix to a coarse message kind."""
    if not external_message_id:
        return "raw"
    for prefix, kind in _MESSAGE_KIND_PREFIXES:
        if external_message_id.startswith(prefix):
            return kind
    return "raw"


@dataclass(frozen=True)
class NeighborFact:
    id: str
    claim: str
    lane: str
    author: str
    date: date
    status: str
    evidence_quote: str
    conflict_group_id: str | None
    similarity: float
    message_kind: str = "raw"


def _row_to_neighbor(row: tuple[Any, ...]) -> NeighborFact:
    return NeighborFact(
        id=str(row[0]),
        claim=row[1],
        lane=row[2],
        author=row[3],
        date=row[4],
        status=row[5],
        evidence_quote=row[6],
        conflict_group_id=str(row[7]) if row[7] is not None else None,
        similarity=float(row[8]),
        message_kind=derive_message_kind(row[9]),
    )


def find_candidate_facts(
    conn: psycopg.Connection,
    *,
    card_id: str,
    embedding: list[float],
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> list[NeighborFact]:
    """Find top-k live/conflict Facts in the same Card across all Lanes by cosine similarity."""
    if top_k <= 0 or not embedding:
        return []

    _apply_hnsw_guard(conn)
    vec_literal = format_vector(embedding)
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH q AS (SELECT %s::vector AS emb)
            SELECT
                f.id,
                f.claim,
                f.lane,
                f.author,
                f.date,
                f.status,
                f.evidence_quote,
                f.conflict_group_id,
                1 - (f.embedding <=> q.emb) AS similarity,
                sm.external_message_id
            FROM facts f
            CROSS JOIN q
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.card_id = %s
              AND f.status IN ('live', 'conflict')
              AND f.embedding IS NOT NULL
              AND (1 - (f.embedding <=> q.emb)) >= %s
            ORDER BY (f.embedding <=> q.emb) ASC
            LIMIT %s
            """,
            (vec_literal, card_id, min_similarity, top_k),
        )
        rows = cur.fetchall()

    return [_row_to_neighbor(row) for row in rows]


def find_candidate_facts_batch(
    conn: psycopg.Connection,
    *,
    card_id: str,
    embeddings: list[list[float]],
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> list[list[NeighborFact]]:
    """Find top-k neighbors for all candidate embeddings in one UNNEST + LATERAL query."""
    if not embeddings:
        return []

    results: list[list[NeighborFact]] = [[] for _ in embeddings]
    if top_k <= 0:
        return results

    non_empty = [(idx, emb) for idx, emb in enumerate(embeddings) if emb]
    if not non_empty:
        return results

    _apply_hnsw_guard(conn)
    vec_literals = [format_vector(emb) for _, emb in non_empty]
    indices = [idx for idx, _ in non_empty]

    with conn.cursor() as cur:
        cur.execute(
            """
            WITH queries AS (
                SELECT idx, vec::vector AS emb
                FROM UNNEST(%s::text[], %s::int[]) AS t(vec, idx)
            )
            SELECT
                q.idx,
                match.id,
                match.claim,
                match.lane,
                match.author,
                match.date,
                match.status,
                match.evidence_quote,
                match.conflict_group_id,
                match.similarity,
                match.external_message_id
            FROM queries q
            CROSS JOIN LATERAL (
                SELECT
                    f.id,
                    f.claim,
                    f.lane,
                    f.author,
                    f.date,
                    f.status,
                    f.evidence_quote,
                    f.conflict_group_id,
                    1 - (f.embedding <=> q.emb) AS similarity,
                    sm.external_message_id,
                    (f.embedding <=> q.emb) AS distance
                FROM facts f
                LEFT JOIN source_messages sm ON sm.id = f.source_message_id
                WHERE f.card_id = %s
                  AND f.status IN ('live', 'conflict')
                  AND f.embedding IS NOT NULL
                  AND (1 - (f.embedding <=> q.emb)) >= %s
                ORDER BY (f.embedding <=> q.emb) ASC
                LIMIT %s
            ) match
            ORDER BY q.idx ASC, match.distance ASC
            """,
            (vec_literals, indices, card_id, min_similarity, top_k),
        )
        rows = cur.fetchall()

    for row in rows:
        results[int(row[0])].append(_row_to_neighbor(row[1:]))

    return results
