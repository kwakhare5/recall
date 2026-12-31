from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import psycopg

from app.judge.embeddings import format_vector

DEFAULT_TOP_K = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.65

_MESSAGE_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("issue:", "issue"),
    ("comment:", "comment"),
    ("review_comment:", "review_comment"),
    ("review:", "review"),
)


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

    vec_literal = format_vector(embedding)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                f.id,
                f.claim,
                f.lane,
                f.author,
                f.date,
                f.status,
                f.evidence_quote,
                f.conflict_group_id,
                1 - (embedding <=> %s::vector) AS similarity,
                sm.external_message_id
            FROM facts f
            LEFT JOIN source_messages sm ON sm.id = f.source_message_id
            WHERE f.card_id = %s
              AND f.status IN ('live', 'conflict')
              AND embedding IS NOT NULL
              AND (1 - (embedding <=> %s::vector)) >= %s
            ORDER BY (embedding <=> %s::vector) ASC
            LIMIT %s
            """,
            (vec_literal, card_id, vec_literal, min_similarity, vec_literal, top_k),
        )
        rows = cur.fetchall()

    return [
        NeighborFact(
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
        for row in rows
    ]
