from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from app.formatting import format_date_label, parse_uuid
from app.config import Settings
from app.extract.client import CandidateFact, extract_facts
from app.extract.verify import verify_evidence_span
from app.groq import accumulate_usage
from app.ingest.service import StoredMessage
from app.judge import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    JudgmentResult,
    NeighborFact,
    cosine_similarity,
    derive_message_kind,
    embed_text,
    embed_texts,
    find_candidate_facts,
    format_vector,
    judge_fact,
)

class StaleTargetError(RuntimeError):
    """Raised when a commit targets a fact that is no longer live or conflicting."""


EmbeddingCacheKey = tuple[str, str, str, int]
_MAX_EMBED_WORKERS = 4
_MAX_JUDGE_WORKERS = 4


class _EmbeddingCache:
    """Thread-safe bounded TTL/LRU cache keyed by (card_id, claim, model, dim)."""

    def __init__(self, *, max_size: int = 1024, ttl_seconds: float = 3600.0) -> None:
        self._max_size = max_size
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._items: OrderedDict[EmbeddingCacheKey, tuple[float, list[float]]] = OrderedDict()

    def get(self, key: EmbeddingCacheKey) -> list[float] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires_at, vec = entry
            if expires_at <= now:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return list(vec)

    def set(self, key: EmbeddingCacheKey, vec: list[float]) -> None:
        expires_at = time.monotonic() + self._ttl_seconds
        copied = list(vec)
        with self._lock:
            self._items[key] = (expires_at, copied)
            self._items.move_to_end(key)
            while len(self._items) > self._max_size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_embedding_cache = _EmbeddingCache()


def _cache_key(card_id: UUID | str, claim: str, settings: Settings) -> EmbeddingCacheKey:
    normalized = " ".join(claim.strip().lower().split())
    return (str(card_id), normalized, settings.embedding_model, settings.embedding_dim)


def get_or_embed_claim(
    *,
    card_id: UUID | str,
    claim: str,
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> list[float]:
    """Return a cached embedding for (card_id, claim, model, dim) or compute and cache it."""
    key = _cache_key(card_id, claim, settings)
    cached = _embedding_cache.get(key)
    if cached is not None:
        return cached
    vec = embed_text(
        claim,
        api_key=settings.gemini_api_key,
        model=settings.embedding_model,
        output_dimensionality=settings.embedding_dim,
        client=http_client,
    )
    _embedding_cache.set(key, vec)
    return vec


def _parse_fact_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return date.today()


@dataclass
class _BatchEntry:
    id: str
    claim: str
    lane: str
    author: str
    date: date
    status: str
    evidence_quote: str
    conflict_group_id: str | None
    embedding: list[float]
    message_kind: str = "raw"


def _merge_neighbors(
    db_neighbors: list[NeighborFact],
    batch_overlay: list[_BatchEntry],
    embedding: list[float],
    *,
    killed_db_ids: set[str],
    promoted_db_ids: set[str] | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> list[NeighborFact]:
    promoted = promoted_db_ids or set()
    merged: list[NeighborFact] = []
    for n in db_neighbors:
        if n.id in killed_db_ids:
            continue
        if n.id in promoted:
            merged.append(replace(n, status="live", conflict_group_id=None))
        else:
            merged.append(n)
    for entry in batch_overlay:
        if entry.status not in ("live", "conflict"):
            continue
        sim = cosine_similarity(embedding, entry.embedding)
        if sim >= min_similarity:
            merged.append(
                NeighborFact(
                    id=entry.id,
                    claim=entry.claim,
                    lane=entry.lane,
                    author=entry.author,
                    date=entry.date,
                    status=entry.status,
                    evidence_quote=entry.evidence_quote,
                    conflict_group_id=entry.conflict_group_id,
                    similarity=sim,
                    message_kind=entry.message_kind,
                )
            )
    merged.sort(key=lambda n: n.similarity, reverse=True)
    return merged[:top_k]


embedding_cache = _embedding_cache


def cache_key(card_id: UUID | str, claim: str, settings: Settings) -> EmbeddingCacheKey:
    return _cache_key(card_id, claim, settings)


def _promote_orphan_in_state(
    batch_overlay: list[_BatchEntry],
    db_neighbors: list[NeighborFact],
    group_id: str,
    *,
    killed_db_ids: set[str],
    promoted_db_ids: set[str],
    db_group_member_counts: dict[str, int] | None = None,
) -> None:
    overlay_survivors = [
        e for e in batch_overlay if e.conflict_group_id == group_id and e.status != "dead"
    ]
    if db_group_member_counts is not None and group_id in db_group_member_counts:
        killed_in_group = sum(
            1
            for n in db_neighbors
            if n.conflict_group_id == group_id and n.id in killed_db_ids
        )
        promoted_in_group = sum(
            1
            for n in db_neighbors
            if n.conflict_group_id == group_id and n.id in promoted_db_ids
        )
        remaining_db = max(
            0, db_group_member_counts[group_id] - killed_in_group - promoted_in_group
        )
        if len(overlay_survivors) + remaining_db == 1:
            if overlay_survivors:
                overlay_survivors[0].status = "live"
                overlay_survivors[0].conflict_group_id = None
            else:
                for n in db_neighbors:
                    if (
                        n.conflict_group_id == group_id
                        and n.id not in killed_db_ids
                        and n.id not in promoted_db_ids
                        and n.status != "dead"
                    ):
                        promoted_db_ids.add(n.id)
                        break
        return

    db_survivors = [
        n
        for n in db_neighbors
        if n.conflict_group_id == group_id
        and n.id not in killed_db_ids
        and n.id not in promoted_db_ids
        and n.status != "dead"
    ]
    if len(overlay_survivors) + len(db_survivors) == 1:
        if overlay_survivors:
            overlay_survivors[0].status = "live"
            overlay_survivors[0].conflict_group_id = None
        else:
            promoted_db_ids.add(db_survivors[0].id)


def _partition_components(
    vectors: list[list[float]],
    min_similarity: float,
    db_neighbors_by_idx: list[list[NeighborFact]] | None = None,
) -> list[list[int]]:
    """Group candidate indices into connected components by similarity and shared DB neighbors/groups."""
    n = len(vectors)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for i in range(n):
        for j in range(i + 1, n):
            if cosine_similarity(vectors[i], vectors[j]) >= min_similarity:
                _union(i, j)

    if db_neighbors_by_idx is not None:
        owner_by_db_id: dict[str, int] = {}
        owner_by_group: dict[str, int] = {}
        for i, neighbors in enumerate(db_neighbors_by_idx):
            for neighbor in neighbors:
                prev = owner_by_db_id.get(neighbor.id)
                if prev is not None:
                    _union(prev, i)
                else:
                    owner_by_db_id[neighbor.id] = i
                if neighbor.conflict_group_id is not None:
                    prev_group = owner_by_group.get(neighbor.conflict_group_id)
                    if prev_group is not None:
                        _union(prev_group, i)
                    else:
                        owner_by_group[neighbor.conflict_group_id] = i

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(_find(i), []).append(i)
    return list(groups.values())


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


def validate_proposal_basics(proposal: Any) -> tuple[UUID, UUID, date, str, str, str]:
    """Validate and normalize proposal references and required text fields."""
    source_id = parse_uuid(proposal.sourceId)
    message_id = parse_uuid(proposal.sourceMessageId)
    if source_id is None or message_id is None:
        raise ValueError("Invalid sourceId or sourceMessageId")
    try:
        fact_date = date.fromisoformat(proposal.date.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid ISO date: {proposal.date}") from exc
    claim = proposal.claim.strip()
    lane = proposal.lane.strip().lower()
    author = proposal.author.strip()
    if not claim or not lane or not author:
        raise ValueError("claim, lane, and author are required")
    return source_id, message_id, fact_date, claim, lane, author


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
        _embedding_cache.set(_cache_key(card_id, candidate.claim, settings), vec)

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


def _promote_orphan_conflict_member(cur: psycopg.Cursor[Any], group_id: UUID) -> UUID | None:
    cur.execute(
        """
        SELECT id
        FROM facts
        WHERE conflict_group_id = %s
          AND status <> 'dead'
        """,
        (group_id,),
    )
    survivors = cur.fetchall()
    if len(survivors) == 1:
        survivor_id: UUID = survivors[0][0]
        cur.execute(
            """
            UPDATE facts
            SET status = 'live',
                conflict_group_id = NULL
            WHERE id = %s
            """,
            (survivor_id,),
        )
        return survivor_id
    return None


def commit_accepted_proposals(
    conn: psycopg.Connection,
    *,
    card_id: UUID,
    proposals: list[Any],
    settings: Settings,
    http_client: httpx.Client | None = None,
    precomputed_embeddings: list[list[float]] | None = None,
    rejected_proposal_ids: set[str] | None = None,
) -> None:
    """Persist accepted proposals with server-side verbatim span verification.

    Raises ValueError on invalid proposal references or fields.
    """
    if precomputed_embeddings is not None and len(precomputed_embeddings) != len(proposals):
        raise ValueError("precomputed_embeddings length must match proposals length")
    if not proposals:
        return

    validated = [validate_proposal_basics(proposal) for proposal in proposals]
    rejected_ids = rejected_proposal_ids or set()
    seen_in_batch_ids: set[str] = set()
    db_target_uuids: set[UUID] = set()
    message_ids: set[UUID] = set()

    for idx, proposal in enumerate(proposals):
        _source_id, message_id, *_ = validated[idx]
        message_ids.add(message_id)
        if proposal.judgment in ("kill", "conflict") and proposal.targetFactId:
            target_ref = proposal.targetFactId
            if target_ref not in rejected_ids and target_ref not in seen_in_batch_ids:
                parsed_target = parse_uuid(target_ref)
                if parsed_target is None:
                    raise ValueError("Invalid targetFactId")
                db_target_uuids.add(parsed_target)
        proposal_id = getattr(proposal, "id", None)
        if proposal_id:
            seen_in_batch_ids.add(proposal_id)

    proposal_id_to_fact_id: dict[str, UUID] = {}

    with conn.cursor() as cur:
        msg_bodies: dict[tuple[UUID, UUID], str] = {}
        if message_ids:
            cur.execute(
                """
                SELECT sm.source_id, sm.id, sm.body
                FROM source_messages sm
                JOIN sources s ON s.id = sm.source_id
                WHERE sm.id = ANY(%s)
                  AND s.card_id = %s
                """,
                (list(message_ids), card_id),
            )
            for src_id, msg_id, body in cur.fetchall():
                msg_bodies[(src_id, msg_id)] = body

        target_groups: dict[UUID, UUID | None] = {}
        target_statuses: dict[UUID, str] = {}
        if db_target_uuids:
            cur.execute(
                """
                SELECT id, conflict_group_id, status
                FROM facts
                WHERE id = ANY(%s)
                  AND card_id = %s
                FOR UPDATE
                """,
                (list(db_target_uuids), card_id),
            )
            for fact_id, group_id, fact_status_db in cur.fetchall():
                target_groups[fact_id] = group_id
                target_statuses[fact_id] = fact_status_db

        for source_id, message_id, *_ in validated:
            if (source_id, message_id) not in msg_bodies:
                raise ValueError("sourceMessageId does not belong to this source and card")
        for parsed_target in db_target_uuids:
            if parsed_target not in target_groups:
                raise ValueError("targetFactId does not belong to this card")
            if target_statuses[parsed_target] not in ("live", "conflict"):
                raise StaleTargetError(
                    "A target fact was already changed or killed. Refresh the card and try again."
                )

        for idx, proposal in enumerate(proposals):
            source_id, message_id, fact_date, claim, lane, author = validated[idx]
            ev_start, ev_end, ev_verified = verify_evidence_span(
                msg_bodies[(source_id, message_id)],
                proposal.evidenceQuote,
            )

            target_uuid: UUID | None = None
            target_conflict_group: UUID | None = None
            if proposal.judgment in ("kill", "conflict") and proposal.targetFactId:
                if proposal.targetFactId in rejected_ids:
                    target_uuid = None
                    target_conflict_group = None
                else:
                    if proposal.targetFactId in proposal_id_to_fact_id:
                        parsed_target = proposal_id_to_fact_id[proposal.targetFactId]
                    else:
                        parsed_target = parse_uuid(proposal.targetFactId)
                    if parsed_target is None:
                        raise ValueError("Invalid targetFactId")
                    if parsed_target not in target_groups:
                        raise ValueError("targetFactId does not belong to this card")
                    target_uuid = parsed_target
                    target_conflict_group = target_groups[parsed_target]

            if precomputed_embeddings is not None:
                vec = precomputed_embeddings[idx]
            else:
                vec = get_or_embed_claim(
                    card_id=card_id,
                    claim=claim,
                    settings=settings,
                    http_client=http_client,
                )

            fact_status = "live"
            replaces_fact_id: UUID | None = None
            conflict_group_id: UUID | None = None
            kill_target = False

            if proposal.judgment == "kill" and not proposal.keepBoth and target_uuid is not None:
                replaces_fact_id = target_uuid
                kill_target = True
            elif proposal.judgment == "conflict" and target_uuid is not None:
                fact_status = "conflict"
                conflict_group_id = target_conflict_group or uuid4()

            cur.execute(
                """
                INSERT INTO facts (
                    card_id,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    embedding
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                RETURNING id
                """,
                (
                    card_id,
                    source_id,
                    message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    fact_status,
                    proposal.evidenceQuote,
                    ev_start,
                    ev_end,
                    ev_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    format_vector(vec),
                ),
            )
            new_fact_id: UUID = cur.fetchone()[0]
            target_groups[new_fact_id] = conflict_group_id

            proposal_id = getattr(proposal, "id", None)
            if proposal_id:
                proposal_id_to_fact_id[proposal_id] = new_fact_id

            if kill_target and target_uuid is not None:
                raw_reason = getattr(proposal, "reason", None)
                killed_reason = (
                    raw_reason.strip()
                    if isinstance(raw_reason, str) and raw_reason.strip()
                    else None
                )
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'dead',
                        conflict_group_id = NULL,
                        killed_by_fact_id = %s,
                        killed_at = now(),
                        killed_reason = %s,
                        killed_on_date = %s,
                        resolved_by = 'ai'
                    WHERE id = %s
                      AND status IN ('live', 'conflict')
                    """,
                    (new_fact_id, killed_reason, fact_date, target_uuid),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    raise StaleTargetError(
                        "A target fact was already changed or killed. Refresh the card and try again."
                    )
                target_groups[target_uuid] = None
                if target_conflict_group is not None:
                    promoted_id = _promote_orphan_conflict_member(cur, target_conflict_group)
                    if promoted_id is not None:
                        target_groups[promoted_id] = None
            elif fact_status == "conflict" and target_uuid is not None and conflict_group_id is not None:
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'conflict',
                        conflict_group_id = %s
                    WHERE id = %s
                      AND status IN ('live', 'conflict')
                    """,
                    (conflict_group_id, target_uuid),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    raise StaleTargetError(
                        "A target fact was already changed or killed. Refresh the card and try again."
                    )
                target_groups[target_uuid] = conflict_group_id

    conn.commit()
