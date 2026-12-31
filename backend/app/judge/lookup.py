from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from app.db import has_v3_schema
from app.judge.embeddings import format_vector

DEFAULT_TOP_K = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.65
DEFAULT_RRF_K = 60

_MESSAGE_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("issue:", "issue"),
    ("comment:", "comment"),
    ("review_comment:", "review_comment"),
    ("review:", "review"),
)

_PGVECTOR_VERSION_CACHE: dict[str, tuple[int, ...] | None] = {}
_PGVECTOR_CACHE_LOCK = threading.Lock()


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

    cache_key = _connection_cache_key(conn)
    version: tuple[int, ...] | None = None
    cached = False

    if cache_key is not None:
        with _PGVECTOR_CACHE_LOCK:
            if cache_key in _PGVECTOR_VERSION_CACHE:
                version = _PGVECTOR_VERSION_CACHE[cache_key]
                cached = True

    if not cached:
        with conn.cursor() as cur:
            cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            row = cur.fetchone()
        version = _parse_pgvector_version(row[0]) if row else None

        if cache_key is not None:
            with _PGVECTOR_CACHE_LOCK:
                _PGVECTOR_VERSION_CACHE[cache_key] = version

    if version is None:
        return

    with conn.cursor() as cur:
        if version >= (0, 8):
            cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        else:
            cur.execute("SET LOCAL hnsw.ef_search = 100")


apply_hnsw_guard = _apply_hnsw_guard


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
    author_association: str | None = None
    review_state: str | None = None
    pr_merged: bool | None = None
    replaces_fact_id: str | None = None
    evidence_verified: bool = True
    sibling_conflict_claims: tuple[str, ...] = ()


def _row_to_neighbor(row: tuple[Any, ...]) -> NeighborFact:
    if len(row) >= 15:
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
            author_association=row[10],
            review_state=row[11],
            pr_merged=bool(row[12]) if row[12] is not None else None,
            replaces_fact_id=str(row[13]) if row[13] is not None else None,
            evidence_verified=bool(row[14]),
        )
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


def rrf_fuse(
    vec_results: list[NeighborFact],
    fts_results: list[NeighborFact],
    *,
    k: int = DEFAULT_RRF_K,
    query_lane: str | None = None,
    lane_boost: float = 0.0,
    top_k: int = DEFAULT_TOP_K,
) -> list[NeighborFact]:
    """Fuse vector-similarity and full-text ranked neighbors with Reciprocal Rank Fusion.

    Applies an optional soft boost for matching lanes without ever hard-filtering lanes.
    """
    if top_k <= 0:
        return []

    by_id: dict[str, NeighborFact] = {}
    scores: dict[str, float] = {}
    norm_lane = query_lane.strip().lower() if query_lane and query_lane.strip() else None

    for rank, fact in enumerate(vec_results, start=1):
        by_id.setdefault(fact.id, fact)
        scores[fact.id] = scores.get(fact.id, 0.0) + 1.0 / (k + rank)

    for rank, fact in enumerate(fts_results, start=1):
        by_id.setdefault(fact.id, fact)
        scores[fact.id] = scores.get(fact.id, 0.0) + 1.0 / (k + rank)

    if norm_lane and lane_boost > 0.0:
        for fid, fact in by_id.items():
            if fact.lane.strip().lower() == norm_lane:
                scores[fid] += lane_boost

    ranked = sorted(
        by_id.values(),
        key=lambda f: (scores[f.id], f.similarity),
        reverse=True,
    )
    return ranked[:top_k]


def load_sibling_conflict_claims(
    conn: psycopg.Connection,
    *,
    card_id: str,
    neighbors_by_idx: list[list[NeighborFact]],
) -> list[list[NeighborFact]]:
    """Attach sibling conflict claims to each conflicted neighbor in one batch query."""
    group_ids = list(
        {
            n.conflict_group_id
            for neighbors in neighbors_by_idx
            for n in neighbors
            if n.conflict_group_id is not None
        }
    )
    if not group_ids:
        return neighbors_by_idx

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, conflict_group_id, claim
            FROM facts
            WHERE card_id = %s
              AND conflict_group_id = ANY(%s::uuid[])
              AND status = 'conflict'
            """,
            (card_id, group_ids),
        )
        rows = cur.fetchall()

    members_by_group: dict[str, list[tuple[str, str]]] = {}
    for fact_id, group_id, claim in rows:
        members_by_group.setdefault(str(group_id), []).append((str(fact_id), str(claim)))

    enriched: list[list[NeighborFact]] = []
    for neighbors in neighbors_by_idx:
        out: list[NeighborFact] = []
        for n in neighbors:
            if n.conflict_group_id is not None and n.conflict_group_id in members_by_group:
                siblings = tuple(
                    claim for fid, claim in members_by_group[n.conflict_group_id] if fid != n.id
                )
                out.append(replace(n, sibling_conflict_claims=siblings))
            else:
                out.append(n)
        enriched.append(out)
    return enriched


_FTS_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


def _build_or_tsquery(query_text: str) -> str:
    """Build a safe OR-joined Postgres tsquery string from query_text tokens."""
    seen: list[str] = []
    seen_set: set[str] = set()
    for raw in _FTS_TOKEN_RE.findall(query_text):
        token = raw.lower()
        if len(token) < 2 or token in seen_set:
            continue
        seen_set.add(token)
        seen.append(token)
        if len(seen) >= 24:
            break
    return " | ".join(seen)


def _fts_neighbors(
    conn: psycopg.Connection,
    *,
    card_id: str,
    vec_literal: str,
    query_text: str,
    limit: int,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
) -> list[NeighborFact]:
    tsquery_str = _build_or_tsquery(query_text)
    if not tsquery_str or limit <= 0:
        return []
    model_filter = ""
    params: list[Any] = [vec_literal, tsquery_str, card_id]
    if embedding_model and embedding_dim:
        model_filter = (
            " AND (f.embedding_model IS NULL OR f.embedding_model = %s)"
            " AND (f.embedding_dim IS NULL OR f.embedding_dim = %s)"
        )
        params.extend([embedding_model, embedding_dim])
    params.append(limit)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            WITH q AS (
                SELECT %s::vector AS emb, to_tsquery('english', %s) AS tsq
            )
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
                sm.author_association,
                sm.review_state,
                s.pr_merged,
                f.replaces_fact_id,
                f.evidence_verified
            FROM facts f
            CROSS JOIN q
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            LEFT JOIN sources s ON s.id = f.source_id
            WHERE f.card_id = %s
              AND f.status IN ('live', 'conflict')
              AND f.embedding IS NOT NULL
              AND f.tsv @@ q.tsq
              {model_filter}
            ORDER BY ts_rank_cd(f.tsv, q.tsq) DESC, (f.embedding <=> q.emb) ASC
            LIMIT %s
            """,
            params,
        )
        rows = cur.fetchall()
    return [_row_to_neighbor(row) for row in rows]


def _fts_neighbors_batch(
    conn: psycopg.Connection,
    *,
    card_id: str,
    indices: list[int],
    vec_literals: list[str],
    tsqueries: list[str],
    limit: int,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
) -> dict[int, list[NeighborFact]]:
    """Run batched full-text neighbor lookup for multiple queries in one UNNEST + LATERAL round-trip."""
    active = [
        (idx, vec_lit, tsq)
        for idx, vec_lit, tsq in zip(indices, vec_literals, tsqueries, strict=True)
        if tsq
    ]
    if not active or limit <= 0:
        return {}

    q_indices = [item[0] for item in active]
    q_vecs = [item[1] for item in active]
    q_tsqs = [item[2] for item in active]
    model_filter = ""
    params: list[Any] = [q_indices, q_vecs, q_tsqs, card_id]
    if embedding_model and embedding_dim:
        model_filter = (
            " AND (f.embedding_model IS NULL OR f.embedding_model = %s)"
            " AND (f.embedding_dim IS NULL OR f.embedding_dim = %s)"
        )
        params.extend([embedding_model, embedding_dim])
    params.append(limit)

    grouped: dict[int, list[NeighborFact]] = {idx: [] for idx in q_indices}
    with conn.cursor() as cur:
        cur.execute(
            f"""
            WITH queries AS (
                SELECT idx, vec::vector AS emb, to_tsquery('english', tsq) AS tsq
                FROM UNNEST(%s::int[], %s::text[], %s::text[]) AS t(idx, vec, tsq)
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
                match.external_message_id,
                match.author_association,
                match.review_state,
                match.pr_merged,
                match.replaces_fact_id,
                match.evidence_verified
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
                    sm.author_association,
                    sm.review_state,
                    s.pr_merged,
                    f.replaces_fact_id,
                    f.evidence_verified,
                    ts_rank_cd(f.tsv, q.tsq) AS rank_score,
                    (f.embedding <=> q.emb) AS distance
                FROM facts f
                LEFT JOIN source_messages sm ON sm.id = f.source_message_id
                LEFT JOIN sources s ON s.id = f.source_id
                WHERE f.card_id = %s
                  AND f.status IN ('live', 'conflict')
                  AND f.embedding IS NOT NULL
                  AND f.tsv @@ q.tsq
                  {model_filter}
                ORDER BY ts_rank_cd(f.tsv, q.tsq) DESC, (f.embedding <=> q.emb) ASC
                LIMIT %s
            ) match
            ORDER BY q.idx ASC, match.rank_score DESC, match.distance ASC
            """,
            params,
        )
        for row in cur.fetchall():
            grouped[int(row[0])].append(_row_to_neighbor(row[1:]))
    return grouped


def find_candidate_facts(
    conn: psycopg.Connection,
    *,
    card_id: str,
    embedding: list[float],
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
    query_text: str | None = None,
    query_lane: str | None = None,
    use_hybrid_rrf: bool = False,
    rrf_k: int = DEFAULT_RRF_K,
    lane_boost: float = 0.0,
) -> list[NeighborFact]:
    """Find top-k live/conflict Facts in the same Card across all Lanes by cosine similarity (or hybrid RRF)."""
    if top_k <= 0 or not embedding:
        return []

    v3 = has_v3_schema(conn)
    _apply_hnsw_guard(conn)
    vec_literal = format_vector(embedding)
    vec_limit = max(top_k * 3, 15) if (use_hybrid_rrf and v3 and query_text) else top_k

    if v3:
        model_filter = ""
        params: list[Any] = [vec_literal, card_id, min_similarity]
        if embedding_model and embedding_dim:
            model_filter = (
                " AND (f.embedding_model IS NULL OR f.embedding_model = %s)"
                " AND (f.embedding_dim IS NULL OR f.embedding_dim = %s)"
            )
            params.extend([embedding_model, embedding_dim])
        params.append(vec_limit)
        with conn.cursor() as cur:
            cur.execute(
                f"""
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
                    sm.external_message_id,
                    sm.author_association,
                    sm.review_state,
                    s.pr_merged,
                    f.replaces_fact_id,
                    f.evidence_verified
                FROM facts f
                CROSS JOIN q
                LEFT JOIN source_messages sm ON sm.id = f.source_message_id
                LEFT JOIN sources s ON s.id = f.source_id
                WHERE f.card_id = %s
                  AND f.status IN ('live', 'conflict')
                  AND f.embedding IS NOT NULL
                  AND (1 - (f.embedding <=> q.emb)) >= %s
                  {model_filter}
                ORDER BY (f.embedding <=> q.emb) ASC
                LIMIT %s
                """,
                params,
            )
            vec_results = [_row_to_neighbor(row) for row in cur.fetchall()]
        if use_hybrid_rrf and query_text:
            fts_results = _fts_neighbors(
                conn,
                card_id=card_id,
                vec_literal=vec_literal,
                query_text=query_text,
                limit=vec_limit,
                embedding_model=embedding_model,
                embedding_dim=embedding_dim,
            )
            return rrf_fuse(
                vec_results,
                fts_results,
                k=rrf_k,
                query_lane=query_lane,
                lane_boost=lane_boost,
                top_k=top_k,
            )
        return vec_results[:top_k]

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
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
    query_texts: list[str] | None = None,
    query_lanes: list[str | None] | None = None,
    use_hybrid_rrf: bool = False,
    rrf_k: int = DEFAULT_RRF_K,
    lane_boost: float = 0.0,
) -> list[list[NeighborFact]]:
    """Find top-k neighbors for all candidate embeddings in one UNNEST + LATERAL query (or hybrid RRF)."""
    if not embeddings:
        return []

    results: list[list[NeighborFact]] = [[] for _ in embeddings]
    if top_k <= 0:
        return results

    non_empty = [(idx, emb) for idx, emb in enumerate(embeddings) if emb]
    if not non_empty:
        return results

    v3 = has_v3_schema(conn)
    _apply_hnsw_guard(conn)
    vec_literals = [format_vector(emb) for _, emb in non_empty]
    indices = [idx for idx, _ in non_empty]
    hybrid_active = bool(use_hybrid_rrf and v3 and query_texts)
    vec_limit = max(top_k * 3, 15) if hybrid_active else top_k

    if v3:
        model_filter = ""
        params: list[Any] = [vec_literals, indices, card_id, min_similarity]
        if embedding_model and embedding_dim:
            model_filter = (
                " AND (f.embedding_model IS NULL OR f.embedding_model = %s)"
                " AND (f.embedding_dim IS NULL OR f.embedding_dim = %s)"
            )
            params.extend([embedding_model, embedding_dim])
        params.append(vec_limit)
        with conn.cursor() as cur:
            cur.execute(
                f"""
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
                    match.external_message_id,
                    match.author_association,
                    match.review_state,
                    match.pr_merged,
                    match.replaces_fact_id,
                    match.evidence_verified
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
                        sm.author_association,
                        sm.review_state,
                        s.pr_merged,
                        f.replaces_fact_id,
                        f.evidence_verified,
                        (f.embedding <=> q.emb) AS distance
                    FROM facts f
                    LEFT JOIN source_messages sm ON sm.id = f.source_message_id
                    LEFT JOIN sources s ON s.id = f.source_id
                    WHERE f.card_id = %s
                      AND f.status IN ('live', 'conflict')
                      AND f.embedding IS NOT NULL
                      AND (1 - (f.embedding <=> q.emb)) >= %s
                      {model_filter}
                    ORDER BY (f.embedding <=> q.emb) ASC
                    LIMIT %s
                ) match
                ORDER BY q.idx ASC, match.distance ASC
                """,
                params,
            )
            rows = cur.fetchall()
        for row in rows:
            results[int(row[0])].append(_row_to_neighbor(row[1:]))

        if hybrid_active and query_texts is not None:
            tsqueries = [
                _build_or_tsquery(query_texts[idx] if idx < len(query_texts) else "")
                for idx in indices
            ]
            fts_by_idx = _fts_neighbors_batch(
                conn,
                card_id=card_id,
                indices=indices,
                vec_literals=vec_literals,
                tsqueries=tsqueries,
                limit=vec_limit,
                embedding_model=embedding_model,
                embedding_dim=embedding_dim,
            )
            for idx in indices:
                q_lane = query_lanes[idx] if query_lanes and idx < len(query_lanes) else None
                results[idx] = rrf_fuse(
                    results[idx],
                    fts_by_idx.get(idx, []),
                    k=rrf_k,
                    query_lane=q_lane,
                    lane_boost=lane_boost,
                    top_k=top_k,
                )
        return results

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
