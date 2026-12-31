from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.errors import upstream_http_error
from app.api.ingest import get_http_client, open_db
from app.api.serializers import derive_github_message_url, format_date_label, parse_uuid
from app.db import has_v3_schema
from app.judge.embeddings import embed_text, format_vector
from app.judge.lookup import apply_hnsw_guard

router = APIRouter()

_VALID_STATUSES = frozenset({"live", "conflict", "dead"})
_RRF_K = 60

_FACT_SELECT_COLUMNS = """
    f.id,
    f.card_id,
    c.name,
    f.source_id,
    s.title,
    s.url,
    f.claim,
    f.lane,
    f.author,
    f.date,
    f.status,
    f.evidence_quote,
    f.evidence_verified,
    f.evidence_start,
    f.evidence_end,
    f.killed_by_fact_id,
    f.killed_reason,
    f.killed_on_date,
    f.conflict_group_id,
    sm.body,
    sm.author,
    sm.posted_at,
    sm.external_message_id
"""


def _serialize_search_row(row: tuple[Any, ...], *, score: float) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": str(row[0]),
        "cardId": str(row[1]),
        "cardName": row[2],
        "sourceId": str(row[3]),
        "sourceTitle": row[4],
        "sourceUrl": row[5],
        "claim": row[6],
        "lane": row[7],
        "author": row[8],
        "date": row[9].isoformat(),
        "dateLabel": format_date_label(row[9]),
        "status": row[10],
        "evidenceQuote": row[11],
        "evidenceVerified": bool(row[12]),
        "score": float(score),
    }
    if row[13] is not None:
        item["evidenceStart"] = int(row[13])
    if row[14] is not None:
        item["evidenceEnd"] = int(row[14])
    if row[15] is not None:
        item["killedByFactId"] = str(row[15])
    if row[16] is not None:
        item["killedReason"] = row[16]
    if row[17] is not None:
        item["killedOnDate"] = row[17].isoformat()
    if row[18] is not None:
        item["conflictGroupId"] = str(row[18])
    if row[19] is not None:
        item["messageBody"] = row[19]
    if row[20] is not None:
        item["messageAuthor"] = row[20]
    if row[21] is not None:
        item["messageDate"] = row[21].date().isoformat()
        item["messageDateLabel"] = format_date_label(row[21])
    message_url = derive_github_message_url(row[5], row[22])
    if message_url is not None:
        item["messageUrl"] = message_url
    return item


def _validate_filters(
    card_id: str | None,
    lane: str | None,
    status: str | None,
) -> tuple[UUID | None, str | None, str | None]:
    parsed_card_id: UUID | None = None
    if card_id is not None and card_id.strip():
        parsed_card_id = parse_uuid(card_id.strip())
        if parsed_card_id is None:
            raise HTTPException(status_code=400, detail="Invalid card_id")

    norm_lane: str | None = None
    if lane is not None:
        stripped = lane.strip().lower()
        if stripped:
            norm_lane = stripped

    norm_status: str | None = None
    if status is not None:
        stripped = status.strip().lower()
        if stripped:
            if stripped not in _VALID_STATUSES:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid status; expected one of: live, conflict, dead",
                )
            norm_status = stripped

    return parsed_card_id, norm_lane, norm_status


def _build_filter_clause(
    card_id: UUID | None,
    lane: str | None,
    status: str | None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if card_id is not None:
        clauses.append("f.card_id = %s")
        params.append(card_id)
    if lane is not None:
        clauses.append("f.lane = %s")
        params.append(lane)
    if status is not None:
        clauses.append("f.status = %s")
        params.append(status)
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _keyword_search(
    conn: psycopg.Connection,
    *,
    query: str,
    card_id: UUID | None,
    lane: str | None,
    status: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    filter_sql, filter_params = _build_filter_clause(card_id, lane, status)
    params: list[Any] = [query, *filter_params, limit]
    with conn.cursor() as cur:
        cur.execute(
            f"""
            WITH q AS (SELECT plainto_tsquery('english', %s) AS tsq)
            SELECT
                {_FACT_SELECT_COLUMNS},
                ts_rank_cd(f.tsv, q.tsq) AS score
            FROM facts f
            CROSS JOIN q
            JOIN cards c ON c.id = f.card_id
            JOIN sources s ON s.id = f.source_id
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.tsv @@ q.tsq
              {filter_sql}
            ORDER BY ts_rank_cd(f.tsv, q.tsq) DESC, f.date DESC, f.created_at DESC
            LIMIT %s
            """,
            params,
        )
        rows = cur.fetchall()
    return [_serialize_search_row(row, score=float(row[23])) for row in rows]


def _rrf_fuse_rows(
    vec_rows: list[tuple[Any, ...]],
    fts_rows: list[tuple[Any, ...]],
    *,
    limit: int,
    k: int = _RRF_K,
) -> list[dict[str, Any]]:
    by_id: dict[str, tuple[Any, ...]] = {}
    rrf_scores: dict[str, float] = {}
    similarities: dict[str, float] = {}
    dates: dict[str, date] = {}

    for rank, row in enumerate(vec_rows, start=1):
        fid = str(row[0])
        by_id.setdefault(fid, row)
        rrf_scores[fid] = rrf_scores.get(fid, 0.0) + 1.0 / (k + rank)
        similarities[fid] = float(row[23])
        dates[fid] = row[9]

    for rank, row in enumerate(fts_rows, start=1):
        fid = str(row[0])
        by_id.setdefault(fid, row)
        rrf_scores[fid] = rrf_scores.get(fid, 0.0) + 1.0 / (k + rank)
        similarities.setdefault(fid, float(row[23]))
        dates.setdefault(fid, row[9])

    ranked_ids = sorted(
        by_id.keys(),
        key=lambda fid: (rrf_scores[fid], similarities[fid], dates[fid]),
        reverse=True,
    )[:limit]
    return [_serialize_search_row(by_id[fid], score=rrf_scores[fid]) for fid in ranked_ids]


def _hybrid_search(
    conn: psycopg.Connection,
    *,
    query: str,
    embedding: list[float],
    embedding_model: str,
    embedding_dim: int,
    card_id: UUID | None,
    lane: str | None,
    status: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    apply_hnsw_guard(conn)
    vec_literal = format_vector(embedding)
    candidate_limit = min(max(limit * 3, 50), 300)
    filter_sql, filter_params = _build_filter_clause(card_id, lane, status)

    vec_params: list[Any] = [
        vec_literal,
        embedding_model,
        embedding_dim,
        *filter_params,
        candidate_limit,
    ]
    fts_params: list[Any] = [
        vec_literal,
        query,
        embedding_model,
        embedding_dim,
        *filter_params,
        candidate_limit,
    ]

    with conn.cursor() as cur:
        cur.execute(
            f"""
            WITH q AS (SELECT %s::vector AS emb)
            SELECT
                {_FACT_SELECT_COLUMNS},
                1 - (f.embedding <=> q.emb) AS similarity
            FROM facts f
            CROSS JOIN q
            JOIN cards c ON c.id = f.card_id
            JOIN sources s ON s.id = f.source_id
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.embedding IS NOT NULL
              AND f.embedding_model = %s
              AND f.embedding_dim = %s
              {filter_sql}
            ORDER BY (f.embedding <=> q.emb) ASC, f.date DESC, f.created_at DESC
            LIMIT %s
            """,
            vec_params,
        )
        vec_rows = cur.fetchall()

        cur.execute(
            f"""
            WITH q AS (
                SELECT %s::vector AS emb, plainto_tsquery('english', %s) AS tsq
            )
            SELECT
                {_FACT_SELECT_COLUMNS},
                1 - (f.embedding <=> q.emb) AS similarity
            FROM facts f
            CROSS JOIN q
            JOIN cards c ON c.id = f.card_id
            JOIN sources s ON s.id = f.source_id
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.embedding IS NOT NULL
              AND f.embedding_model = %s
              AND f.embedding_dim = %s
              AND f.tsv @@ q.tsq
              {filter_sql}
            ORDER BY ts_rank_cd(f.tsv, q.tsq) DESC, (f.embedding <=> q.emb) ASC, f.date DESC
            LIMIT %s
            """,
            fts_params,
        )
        fts_rows = cur.fetchall()

    return _rrf_fuse_rows(vec_rows, fts_rows, limit=limit)


@router.get("/search")
def search_facts(
    request: Request,
    q: str = "",
    card_id: str | None = None,
    lane: str | None = None,
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    semantic: bool = False,
    http_client: httpx.Client | None = Depends(get_http_client),
) -> dict[str, Any]:
    cleaned_q = q.strip()
    if not cleaned_q:
        return {"query": "", "semantic": semantic, "results": []}

    parsed_card_id, norm_lane, norm_status = _validate_filters(card_id, lane, status)

    if not semantic:
        with open_db(request) as conn:
            if not has_v3_schema(conn):
                raise HTTPException(status_code=503, detail="Search index unavailable")
            results = _keyword_search(
                conn,
                query=cleaned_q,
                card_id=parsed_card_id,
                lane=norm_lane,
                status=norm_status,
                limit=limit,
            )
        return {"query": cleaned_q, "semantic": False, "results": results}

    with open_db(request) as conn:
        if not has_v3_schema(conn):
            raise HTTPException(status_code=503, detail="Search index unavailable")

    settings = request.app.state.settings
    try:
        query_embedding = embed_text(
            cleaned_q,
            api_key=settings.gemini_api_key,
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            client=http_client,
        )
    except (httpx.HTTPStatusError, httpx.RequestError) as exc:
        raise upstream_http_error(exc, service="Embedding provider") from exc

    with open_db(request) as conn:
        results = _hybrid_search(
            conn,
            query=cleaned_q,
            embedding=query_embedding,
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            card_id=parsed_card_id,
            lane=norm_lane,
            status=norm_status,
            limit=limit,
        )
    return {"query": cleaned_q, "semantic": True, "results": results}
