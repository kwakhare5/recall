from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from app.config import Settings
from app.extract.client import CandidateFact, extract_facts
from app.formatting import format_date_label, parse_uuid
from app.groq import accumulate_usage
from app.ingest.commit import (
    StaleTargetError,
    _promote_orphan_conflict_member,
    commit_accepted_proposals,
    validate_proposal_basics,
)
from app.ingest.embedding_cache import (
    EmbeddingCache,
    EmbeddingCacheKey,
    cache_key,
    embedding_cache,
    get_or_embed_claim,
)
from app.ingest.overlay import (
    _BatchEntry,
    _merge_neighbors,
    _partition_components,
    _promote_orphan_in_state,
)
from app.ingest.service import StoredMessage
from app.judge import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    JudgmentResult,
    NeighborFact,
    derive_message_kind,
    embed_text,
    embed_texts,
    find_candidate_facts,
    judge_fact,
)

_MAX_EMBED_WORKERS = 4
_MAX_JUDGE_WORKERS = 4

# Backward-compat alias for callers/tests importing private names from app.ingest.workflow.
_embedding_cache = embedding_cache


def _cache_key(card_id: UUID | str, claim: str, settings: Settings) -> EmbeddingCacheKey:
    """Backward-compat wrapper; card_id is ignored because cache keys are global."""
    del card_id
    return cache_key(claim, settings)


def _parse_fact_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return date.today()


def embed_claims(
    claims: list[str],
    *,
    settings: Settings,
    http_client: httpx.Client | None = None,
    embed_fn: Callable[..., list[float]] = embed_text,
) -> list[list[float]]:
    """Embed claims via batchEmbedContents for the default embedder, or bounded parallel calls for custom embed_fn."""
    if not claims:
        return []

    if embed_fn is embed_text:
        return embed_texts(
            claims,
            api_key=settings.gemini_api_key,
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            client=http_client,
        )

    def _embed_one(claim: str) -> list[float]:
        if http_client is not None:
            return embed_fn(
                claim,
                api_key=settings.gemini_api_key,
                model=settings.embedding_model,
                output_dimensionality=settings.embedding_dim,
                client=http_client,
            )
        return embed_fn(
            claim,
            api_key=settings.gemini_api_key,
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
        )

    if len(claims) == 1:
        return [_embed_one(claims[0])]
    with ThreadPoolExecutor(max_workers=min(_MAX_EMBED_WORKERS, len(claims))) as executor:
        return list(executor.map(_embed_one, claims))


def build_proposals(
    conn: psycopg.Connection | None,
    *,
    card_id: UUID,
    source_id: str,
    source_label: str,
    new_messages: list[StoredMessage],
    settings: Settings,
    http_client: httpx.Client | None = None,
    conn_factory: Callable[[], AbstractContextManager[psycopg.Connection]] | None = None,
    usage_out: dict[str, int] | None = None,
    find_neighbors: Callable[[list[float]], list[NeighborFact]] | None = None,
    extract_fn: Callable[..., list[CandidateFact]] = extract_facts,
    embed_fn: Callable[..., list[float]] = embed_text,
    judge_fn: Callable[..., JudgmentResult] = judge_fact,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    min_chat_interval_s: float = 0.0,
) -> list[dict[str, Any]]:
    """Extract candidate Facts in chronological order, compare against DB + same-batch overlay, and judge."""
    last_chat_at = 0.0
    usage_lock = threading.Lock()

    def _pace_chat() -> None:
        nonlocal last_chat_at
        if min_chat_interval_s <= 0.0:
            return
        if last_chat_at > 0.0:
            wait = min_chat_interval_s - (time.perf_counter() - last_chat_at)
            if wait > 0:
                time.sleep(wait)
        last_chat_at = time.perf_counter()

    extract_usage: dict[str, int] = {}
    try:
        if extract_fn is extract_facts:
            candidates = extract_facts(
                new_messages,
                api_key=settings.chat_api_key,
                model=settings.extraction_model,
                api_url=settings.chat_api_url,
                batch_size=settings.extract_batch_size,
                client=http_client,
                usage_out=extract_usage if usage_out is not None else None,
                before_call=_pace_chat,
            )
        else:
            _pace_chat()
            extract_kwargs: dict[str, Any] = {
                "api_key": settings.chat_api_key,
                "model": settings.extraction_model,
            }
            if usage_out is not None:
                extract_kwargs["usage_out"] = extract_usage
            candidates = extract_fn(new_messages, **extract_kwargs)
    finally:
        if usage_out is not None:
            accumulate_usage(usage_out, extract_usage)

    msg_order = {
        msg.id: (msg.posted_at, msg.external_message_id)
        for msg in new_messages
    }
    msg_kind_by_id = {
        msg.id: derive_message_kind(msg.external_message_id)
        for msg in new_messages
    }
    max_msg_key = max(
        msg_order.values(),
        default=(datetime.min.replace(tzinfo=timezone.utc), ""),
    )
    ordered_candidates = [
        candidate
        for _, candidate in sorted(
            enumerate(candidates),
            key=lambda pair: (
                msg_order.get(pair[1].source_message_id, max_msg_key)[0],
                msg_order.get(pair[1].source_message_id, max_msg_key)[1],
                pair[0],
            ),
        )
    ]

    if not ordered_candidates:
        return []

    vectors = embed_claims(
        [candidate.claim for candidate in ordered_candidates],
        settings=settings,
        http_client=http_client,
        embed_fn=embed_fn,
    )
    for candidate, vec in zip(ordered_candidates, vectors, strict=True):
        embedding_cache.set(cache_key(candidate.claim, settings), vec)

    # Fetch DB neighbors and full conflict-group counts in one short DB scope before any judge LLM call.
    db_group_member_counts: dict[str, int] = {}

    def _load_group_counts(read_conn: psycopg.Connection) -> dict[str, int]:
        group_ids = list(
            {
                n.conflict_group_id
                for neighbors in db_neighbors_by_idx
                for n in neighbors
                if n.conflict_group_id is not None
            }
        )
        if not group_ids:
            return {}
        parsed_groups = [parse_uuid(gid) for gid in group_ids]
        valid_groups = [gid for gid in parsed_groups if gid is not None]
        if not valid_groups:
            return {}
        with read_conn.cursor() as cur:
            cur.execute(
                """
                SELECT conflict_group_id, COUNT(*)
                FROM facts
                WHERE card_id = %s
                  AND conflict_group_id = ANY(%s)
                  AND status <> 'dead'
                GROUP BY conflict_group_id
                """,
                (card_id, valid_groups),
            )
            return {str(row[0]): int(row[1]) for row in cur.fetchall()}

    if find_neighbors is not None:
        db_neighbors_by_idx = [find_neighbors(vec) for vec in vectors]
    elif conn_factory is not None:
        with conn_factory() as read_conn:
            db_neighbors_by_idx = [
                find_candidate_facts(
                    read_conn,
                    card_id=str(card_id),
                    embedding=vec,
                    top_k=top_k,
                    min_similarity=min_similarity,
                )
                for vec in vectors
            ]
            db_group_member_counts = _load_group_counts(read_conn)
    elif conn is not None:
        db_neighbors_by_idx = [
            find_candidate_facts(
                conn,
                card_id=str(card_id),
                embedding=vec,
                top_k=top_k,
                min_similarity=min_similarity,
            )
            for vec in vectors
        ]
        db_group_member_counts = _load_group_counts(conn)
    else:
        db_neighbors_by_idx = [[] for _ in vectors]

    def _judge_component(comp_indices: list[int]) -> list[tuple[int, dict[str, Any]]]:
        comp_results: list[tuple[int, dict[str, Any]]] = []
        batch_overlay: list[_BatchEntry] = []
        batch_by_id: dict[str, _BatchEntry] = {}
        killed_db_ids: set[str] = set()
        promoted_db_ids: set[str] = set()

        for idx in comp_indices:
            candidate = ordered_candidates[idx]
            vec = vectors[idx]
            db_neighbors = db_neighbors_by_idx[idx]
            cand_kind = msg_kind_by_id.get(candidate.source_message_id, "raw")

            neighbors = _merge_neighbors(
                db_neighbors,
                batch_overlay,
                vec,
                killed_db_ids=killed_db_ids,
                promoted_db_ids=promoted_db_ids,
                top_k=top_k,
                min_similarity=min_similarity,
            )
            if neighbors:
                _pace_chat()
            judge_usage: dict[str, int] = {}
            try:
                if judge_fn is judge_fact:
                    judgment = judge_fact(
                        claim=candidate.claim,
                        author=candidate.author,
                        date=candidate.date,
                        candidates=neighbors,
                        api_key=settings.chat_api_key,
                        model=settings.judgment_model,
                        evidence_quote=candidate.evidence_quote,
                        message_kind=cand_kind,
                        api_url=settings.chat_api_url,
                        client=http_client,
                        usage_out=judge_usage if usage_out is not None else None,
                    )
                else:
                    judge_kwargs: dict[str, Any] = {
                        "claim": candidate.claim,
                        "author": candidate.author,
                        "date": candidate.date,
                        "candidates": neighbors,
                        "api_key": settings.chat_api_key,
                        "model": settings.judgment_model,
                        "evidence_quote": candidate.evidence_quote,
                        "message_kind": cand_kind,
                    }
                    if usage_out is not None:
                        judge_kwargs["usage_out"] = judge_usage
                    judgment = judge_fn(**judge_kwargs)
            finally:
                if usage_out is not None:
                    with usage_lock:
                        accumulate_usage(usage_out, judge_usage)

            target_neighbor = next(
                (n for n in neighbors if n.id == judgment.target_fact_id),
                None,
            )
            try:
                parsed_date = date.fromisoformat(candidate.date)
                date_label = format_date_label(parsed_date)
            except ValueError:
                parsed_date = _parse_fact_date(candidate.date)
                date_label = candidate.date

            proposal_id = str(uuid4())
            item: dict[str, Any] = {
                "id": proposal_id,
                "sourceId": source_id,
                "sourceMessageId": candidate.source_message_id,
                "claim": candidate.claim,
                "lane": candidate.lane,
                "author": candidate.author,
                "date": candidate.date,
                "dateLabel": date_label,
                "sourceLabel": source_label,
                "evidenceQuote": candidate.evidence_quote,
                "evidenceStart": candidate.evidence_start,
                "evidenceEnd": candidate.evidence_end,
                "evidenceVerified": candidate.evidence_verified,
                "judgment": judgment.judgment,
                "reason": judgment.reason,
                "accepted": True,
                "keepBoth": False,
            }
            if target_neighbor is not None:
                item["targetFactId"] = target_neighbor.id
                item["targetClaim"] = target_neighbor.claim
                item["targetDateLabel"] = format_date_label(target_neighbor.date)

            entry_status = "live"
            entry_group: str | None = None
            if target_neighbor is not None:
                target_batch = batch_by_id.get(target_neighbor.id)
                if judgment.judgment == "kill":
                    if target_batch is not None:
                        old_group = target_batch.conflict_group_id
                        target_batch.status = "dead"
                        target_batch.conflict_group_id = None
                        if old_group is not None:
                            _promote_orphan_in_state(
                                batch_overlay,
                                db_neighbors,
                                old_group,
                                killed_db_ids=killed_db_ids,
                                promoted_db_ids=promoted_db_ids,
                                db_group_member_counts=db_group_member_counts,
                            )
                    else:
                        old_group = target_neighbor.conflict_group_id
                        killed_db_ids.add(target_neighbor.id)
                        if old_group is not None:
                            _promote_orphan_in_state(
                                batch_overlay,
                                db_neighbors,
                                old_group,
                                killed_db_ids=killed_db_ids,
                                promoted_db_ids=promoted_db_ids,
                                db_group_member_counts=db_group_member_counts,
                            )
                elif judgment.judgment == "conflict":
                    entry_status = "conflict"
                    if target_batch is not None:
                        entry_group = target_batch.conflict_group_id or str(uuid4())
                        target_batch.status = "conflict"
                        target_batch.conflict_group_id = entry_group
                    else:
                        entry_group = target_neighbor.conflict_group_id or str(uuid4())

            entry = _BatchEntry(
                id=proposal_id,
                claim=candidate.claim,
                lane=candidate.lane,
                author=candidate.author,
                date=parsed_date,
                status=entry_status,
                evidence_quote=candidate.evidence_quote,
                conflict_group_id=entry_group,
                embedding=vec,
                message_kind=cand_kind,
            )
            batch_overlay.append(entry)
            batch_by_id[proposal_id] = entry
            comp_results.append((idx, item))

        return comp_results

    components = _partition_components(vectors, min_similarity, db_neighbors_by_idx)
    proposals_by_idx: dict[int, dict[str, Any]] = {}
    if min_chat_interval_s > 0.0 or len(components) <= 1:
        for comp in components:
            for idx, item in _judge_component(comp):
                proposals_by_idx[idx] = item
    else:
        with ThreadPoolExecutor(max_workers=min(_MAX_JUDGE_WORKERS, len(components))) as executor:
            for comp_results in executor.map(_judge_component, components):
                for idx, item in comp_results:
                    proposals_by_idx[idx] = item

    return [proposals_by_idx[i] for i in range(len(ordered_candidates))]


__all__ = [
    "EmbeddingCache",
    "EmbeddingCacheKey",
    "StaleTargetError",
    "_BatchEntry",
    "_cache_key",
    "_embedding_cache",
    "_merge_neighbors",
    "_partition_components",
    "_promote_orphan_conflict_member",
    "_promote_orphan_in_state",
    "build_proposals",
    "cache_key",
    "commit_accepted_proposals",
    "embed_claims",
    "embedding_cache",
    "get_or_embed_claim",
    "validate_proposal_basics",
]
