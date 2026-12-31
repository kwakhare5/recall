from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from app.judge import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    NeighborFact,
    cosine_similarity,
)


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
