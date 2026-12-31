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
from app.db import has_v3_schema
from app.extract.client import CandidateFact, extract_facts
from app.formatting import format_date_label, parse_uuid
from app.groq import accumulate_usage
from app.ingest.commit import (
    StaleTargetError,
    commit_accepted_proposals,
    validate_proposal_basics,
)
from app.ingest.embedding_cache import (
    EmbeddingCache,
    EmbeddingCacheKey,
    cache_key,
    embedding_cache,
    get_or_embed_claim,
    load_embedding_from_db,
    save_embedding_to_db,
)
from app.ingest.overlay import (
    _BatchEntry,
    _merge_neighbors,
    _partition_components,
    _promote_orphan_in_state,
)
from app.ingest.service import StoredMessage, load_recent_source_messages
from app.judge import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    JudgmentResult,
    NeighborFact,
    derive_message_kind,
    embed_text,
    embed_texts,
    find_candidate_facts,
    find_candidate_facts_batch,
    judge_fact,
)
from app.judge.engine import (
    BatchJudgmentItem,
    judge_facts_batch,
    should_escalate_to_frontier,
)
from app.judge.lookup import load_sibling_conflict_claims

_MAX_EMBED_WORKERS = 4
_MAX_JUDGE_WORKERS = 4
_MAX_JUDGE_BATCH_SIZE = 8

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
    models_used_out: list[str] | None = None,
    find_neighbors: Callable[[list[float]], list[NeighborFact]] | None = None,
    extract_fn: Callable[..., list[CandidateFact]] = extract_facts,
    embed_fn: Callable[..., list[float]] = embed_text,
    judge_fn: Callable[..., JudgmentResult] = judge_fact,
    existing_lanes: list[str] | None = None,
    source_pr_merged: bool | None = None,
    reused_source: bool = False,
    prior_messages: list[StoredMessage] | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    min_chat_interval_s: float = 0.0,
    on_stage: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Extract candidate Facts in chronological order, compare against DB + same-batch overlay, and judge."""
    lanes_for_extract: list[str] | None = existing_lanes
    loaded_prior: list[StoredMessage] | None = prior_messages
    need_lanes = lanes_for_extract is None
    need_prior = (
        loaded_prior is None
        and reused_source
        and settings.extract_context_window > 0
        and parse_uuid(source_id) is not None
    )

    if need_lanes or need_prior:
        def _load_extract_context(read_conn: psycopg.Connection) -> None:
            nonlocal lanes_for_extract, loaded_prior
            if need_lanes:
                with read_conn.cursor() as cur:
                    cur.execute(
                        "SELECT DISTINCT lane FROM facts WHERE card_id = %s ORDER BY lane",
                        (card_id,),
                    )
                    lanes_for_extract = [str(row[0]) for row in cur.fetchall() if row[0]]
            if need_prior:
                loaded_prior = load_recent_source_messages(
                    read_conn,
                    source_id=source_id,
                    limit=settings.extract_context_window,
                )

        if conn_factory is not None:
            with conn_factory() as read_conn:
                _load_extract_context(read_conn)
        elif conn is not None:
            _load_extract_context(conn)

    last_chat_at = 0.0
    pace_lock = threading.Lock()
    usage_lock = threading.Lock()

    def _pace_chat() -> None:
        nonlocal last_chat_at
        if min_chat_interval_s <= 0.0:
            return
        with pace_lock:
            if last_chat_at > 0.0:
                wait = min_chat_interval_s - (time.perf_counter() - last_chat_at)
                if wait > 0:
                    time.sleep(wait)
            last_chat_at = time.perf_counter()

    if on_stage is not None:
        on_stage("extracting")

    extract_usage: dict[str, int] = {}
    try:
        if extract_fn is extract_facts:
            candidates = extract_facts(
                new_messages,
                api_key=settings.chat_api_key,
                model=settings.extraction_model,
                api_url=settings.chat_api_url,
                batch_size=settings.extract_batch_size,
                max_chunk_chars=settings.extract_max_chunk_chars,
                parallel=(min_chat_interval_s <= 0.0),
                max_tokens=settings.chat_max_tokens,
                reasoning_effort=settings.chat_reasoning_effort,
                existing_lanes=lanes_for_extract,
                context_window=settings.extract_context_window,
                prior_messages=loaded_prior,
                source_title=source_label,
                repair_quotes=settings.enable_quote_repair,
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
    msg_by_id = {msg.id: msg for msg in new_messages}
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

    if on_stage is not None:
        on_stage("embedding")

    vectors_opt: list[list[float] | None] = [None] * len(ordered_candidates)
    missing_indices_by_key: dict[EmbeddingCacheKey, list[int]] = {}
    missing_claims: list[str] = []
    missing_keys: list[EmbeddingCacheKey] = []

    for idx, candidate in enumerate(ordered_candidates):
        key = cache_key(candidate.claim, settings)
        cached_vec = embedding_cache.get(key)
        if cached_vec is not None:
            vectors_opt[idx] = cached_vec
            continue
        if key not in missing_indices_by_key:
            missing_indices_by_key[key] = []
            missing_claims.append(candidate.claim)
            missing_keys.append(key)
        missing_indices_by_key[key].append(idx)

    v3_schema = False
    if conn_factory is not None:
        with conn_factory() as check_conn:
            v3_schema = has_v3_schema(check_conn)
    elif conn is not None:
        v3_schema = has_v3_schema(conn)

    if missing_claims and v3_schema:
        def _load_db_cache(read_conn: psycopg.Connection) -> None:
            remaining_claims: list[str] = []
            remaining_keys: list[EmbeddingCacheKey] = []
            for key, claim in zip(missing_keys, missing_claims, strict=True):
                db_vec = load_embedding_from_db(read_conn, key)
                if db_vec is not None:
                    embedding_cache.set(key, db_vec)
                    for idx in missing_indices_by_key[key]:
                        vectors_opt[idx] = db_vec
                else:
                    remaining_claims.append(claim)
                    remaining_keys.append(key)
            missing_claims[:] = remaining_claims
            missing_keys[:] = remaining_keys

        if conn_factory is not None:
            with conn_factory() as read_conn:
                _load_db_cache(read_conn)
        elif conn is not None:
            _load_db_cache(conn)

    if missing_claims:
        computed_vectors = embed_claims(
            missing_claims,
            settings=settings,
            http_client=http_client,
            embed_fn=embed_fn,
        )
        for key, vec in zip(missing_keys, computed_vectors, strict=True):
            embedding_cache.set(key, vec)
            for idx in missing_indices_by_key[key]:
                vectors_opt[idx] = vec
        if v3_schema:
            if conn_factory is not None:
                with conn_factory() as write_conn:
                    for key, vec in zip(missing_keys, computed_vectors, strict=True):
                        save_embedding_to_db(write_conn, key, vec)
                    write_conn.commit()
            elif conn is not None:
                for key, vec in zip(missing_keys, computed_vectors, strict=True):
                    save_embedding_to_db(conn, key, vec)

    vectors = [vec for vec in vectors_opt if vec is not None]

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

    query_texts = [c.claim for c in ordered_candidates]
    query_lanes = [c.lane for c in ordered_candidates]

    if find_neighbors is not None:
        db_neighbors_by_idx = [find_neighbors(vec) for vec in vectors]
    elif conn_factory is not None:
        with conn_factory() as read_conn:
            db_neighbors_by_idx = find_candidate_facts_batch(
                read_conn,
                card_id=str(card_id),
                embeddings=vectors,
                top_k=top_k,
                min_similarity=min_similarity,
                embedding_model=settings.embedding_model,
                embedding_dim=settings.embedding_dim,
                query_texts=query_texts,
                query_lanes=query_lanes,
                use_hybrid_rrf=settings.enable_hybrid_rrf,
                lane_boost=settings.rrf_lane_boost,
            )
            if v3_schema:
                db_neighbors_by_idx = load_sibling_conflict_claims(
                    read_conn,
                    card_id=str(card_id),
                    neighbors_by_idx=db_neighbors_by_idx,
                )
            db_group_member_counts = _load_group_counts(read_conn)
    elif conn is not None:
        db_neighbors_by_idx = find_candidate_facts_batch(
            conn,
            card_id=str(card_id),
            embeddings=vectors,
            top_k=top_k,
            min_similarity=min_similarity,
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            query_texts=query_texts,
            query_lanes=query_lanes,
            use_hybrid_rrf=settings.enable_hybrid_rrf,
            lane_boost=settings.rrf_lane_boost,
        )
        if v3_schema:
            db_neighbors_by_idx = load_sibling_conflict_claims(
                conn,
                card_id=str(card_id),
                neighbors_by_idx=db_neighbors_by_idx,
            )
        db_group_member_counts = _load_group_counts(conn)
    else:
        db_neighbors_by_idx = [[] for _ in vectors]

    def _build_proposal_item(
        candidate: CandidateFact,
        judgment: JudgmentResult,
        neighbors: list[NeighborFact],
    ) -> tuple[str, date, dict[str, Any], NeighborFact | None]:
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
        if judgment.confidence is not None:
            item["confidence"] = judgment.confidence
        return proposal_id, parsed_date, item, target_neighbor

    def _maybe_escalate(
        candidate: CandidateFact,
        judgment: JudgmentResult,
        neighbors: list[NeighborFact],
        *,
        cand_kind: str,
        src_msg: StoredMessage | None,
        judge_usage: dict[str, int],
    ) -> JudgmentResult:
        if not settings.frontier_model or not neighbors:
            return judgment
        if not should_escalate_to_frontier(
            judgment,
            neighbors,
            evidence_verified=candidate.evidence_verified,
        ):
            return judgment
        _pace_chat()
        if models_used_out is not None and settings.frontier_model:
            with usage_lock:
                if settings.frontier_model not in models_used_out:
                    models_used_out.append(settings.frontier_model)
        return judge_fact(
            claim=candidate.claim,
            author=candidate.author,
            date=candidate.date,
            candidates=neighbors,
            api_key=settings.frontier_api_key or settings.chat_api_key,
            model=settings.frontier_model,
            evidence_quote=candidate.evidence_quote,
            message_kind=cand_kind,
            lane=candidate.lane,
            evidence_verified=candidate.evidence_verified,
            author_association=src_msg.author_association if src_msg else None,
            review_state=src_msg.review_state if src_msg else None,
            pr_merged=source_pr_merged,
            request_confidence=True,
            api_url=settings.frontier_api_url or settings.chat_api_url,
            client=http_client,
            usage_out=judge_usage if usage_out is not None else None,
            max_tokens=settings.chat_max_tokens,
            reasoning_effort=settings.chat_reasoning_effort,
        )

    def _judge_component(comp_indices: list[int]) -> list[tuple[int, dict[str, Any]]]:
        comp_results: list[tuple[int, dict[str, Any]]] = []
        batch_overlay: list[_BatchEntry] = []
        batch_by_id: dict[str, _BatchEntry] = {}
        killed_db_ids: set[str] = set()
        promoted_db_ids: set[str] = set()
        comp_db_by_id: dict[str, NeighborFact] = {}
        for comp_i in comp_indices:
            for neighbor in db_neighbors_by_idx[comp_i]:
                comp_db_by_id.setdefault(neighbor.id, neighbor)
        component_db_neighbors = list(comp_db_by_id.values())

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
                    src_msg = msg_by_id.get(candidate.source_message_id)
                    judgment = judge_fact(
                        claim=candidate.claim,
                        author=candidate.author,
                        date=candidate.date,
                        candidates=neighbors,
                        api_key=settings.chat_api_key,
                        model=settings.judgment_model,
                        evidence_quote=candidate.evidence_quote,
                        message_kind=cand_kind,
                        lane=candidate.lane,
                        evidence_verified=candidate.evidence_verified,
                        author_association=src_msg.author_association if src_msg else None,
                        review_state=src_msg.review_state if src_msg else None,
                        pr_merged=source_pr_merged,
                        api_url=settings.chat_api_url,
                        client=http_client,
                        usage_out=judge_usage if usage_out is not None else None,
                        max_tokens=settings.chat_max_tokens,
                        reasoning_effort=settings.chat_reasoning_effort,
                    )
                    judgment = _maybe_escalate(
                        candidate,
                        judgment,
                        neighbors,
                        cand_kind=cand_kind,
                        src_msg=src_msg,
                        judge_usage=judge_usage,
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

            proposal_id, parsed_date, item, target_neighbor = _build_proposal_item(
                candidate, judgment, neighbors
            )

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
                                component_db_neighbors,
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
                                component_db_neighbors,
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

    def _judge_single_batch(batch_indices: list[int]) -> list[tuple[int, dict[str, Any]]]:
        batch_items = [
            BatchJudgmentItem(
                id=str(idx),
                claim=ordered_candidates[idx].claim,
                author=ordered_candidates[idx].author,
                date=ordered_candidates[idx].date,
                candidates=db_neighbors_by_idx[idx],
                evidence_quote=ordered_candidates[idx].evidence_quote,
                message_kind=msg_kind_by_id.get(ordered_candidates[idx].source_message_id, "raw"),
                lane=ordered_candidates[idx].lane,
                evidence_verified=ordered_candidates[idx].evidence_verified,
                author_association=(
                    msg_by_id[ordered_candidates[idx].source_message_id].author_association
                    if ordered_candidates[idx].source_message_id in msg_by_id
                    else None
                ),
                review_state=(
                    msg_by_id[ordered_candidates[idx].source_message_id].review_state
                    if ordered_candidates[idx].source_message_id in msg_by_id
                    else None
                ),
                pr_merged=source_pr_merged,
            )
            for idx in batch_indices
        ]
        batch_usage: dict[str, int] = {}
        _pace_chat()
        try:
            judgments = judge_facts_batch(
                batch_items,
                api_key=settings.chat_api_key,
                model=settings.judgment_model,
                api_url=settings.chat_api_url,
                client=http_client,
                usage_out=batch_usage if usage_out is not None else None,
                max_tokens=settings.chat_max_tokens,
                reasoning_effort=settings.chat_reasoning_effort,
            )
            judgments = [
                _maybe_escalate(
                    ordered_candidates[idx],
                    judgment,
                    db_neighbors_by_idx[idx],
                    cand_kind=msg_kind_by_id.get(ordered_candidates[idx].source_message_id, "raw"),
                    src_msg=msg_by_id.get(ordered_candidates[idx].source_message_id),
                    judge_usage=batch_usage,
                )
                for idx, judgment in zip(batch_indices, judgments, strict=True)
            ]
        finally:
            if usage_out is not None:
                with usage_lock:
                    accumulate_usage(usage_out, batch_usage)

        batch_results: list[tuple[int, dict[str, Any]]] = []
        for idx, judgment in zip(batch_indices, judgments, strict=True):
            _, _, item, _ = _build_proposal_item(
                ordered_candidates[idx], judgment, db_neighbors_by_idx[idx]
            )
            batch_results.append((idx, item))
        return batch_results

    components = _partition_components(vectors, min_similarity, db_neighbors_by_idx)
    if components and on_stage is not None:
        on_stage("judging")
    proposals_by_idx: dict[int, dict[str, Any]] = {}
    if judge_fn is judge_fact:
        single_with_neighbors: list[int] = []
        multi_comps: list[list[int]] = []
        for comp in components:
            if len(comp) == 1:
                idx = comp[0]
                if not db_neighbors_by_idx[idx]:
                    judgment = JudgmentResult(
                        judgment="unrelated",
                        target_fact_id=None,
                        reason="No similar existing facts in this card.",
                    )
                    _, _, item, _ = _build_proposal_item(ordered_candidates[idx], judgment, [])
                    proposals_by_idx[idx] = item
                else:
                    single_with_neighbors.append(idx)
            else:
                multi_comps.append(comp)

        single_chunks = [
            single_with_neighbors[start : start + _MAX_JUDGE_BATCH_SIZE]
            for start in range(0, len(single_with_neighbors), _MAX_JUDGE_BATCH_SIZE)
        ]
        total_tasks = len(single_chunks) + len(multi_comps)
        if min_chat_interval_s > 0.0 or total_tasks <= 1:
            for chunk in single_chunks:
                for idx, item in _judge_single_batch(chunk):
                    proposals_by_idx[idx] = item
            for comp in multi_comps:
                for idx, item in _judge_component(comp):
                    proposals_by_idx[idx] = item
        else:
            with ThreadPoolExecutor(max_workers=min(_MAX_JUDGE_WORKERS, total_tasks)) as executor:
                futures = [executor.submit(_judge_single_batch, chunk) for chunk in single_chunks]
                futures.extend(executor.submit(_judge_component, comp) for comp in multi_comps)
                for future in futures:
                    for idx, item in future.result():
                        proposals_by_idx[idx] = item
    elif min_chat_interval_s > 0.0 or len(components) <= 1:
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
    "_promote_orphan_in_state",
    "build_proposals",
    "cache_key",
    "commit_accepted_proposals",
    "embed_claims",
    "embedding_cache",
    "get_or_embed_claim",
    "validate_proposal_basics",
]
