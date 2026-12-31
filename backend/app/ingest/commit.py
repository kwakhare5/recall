from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from app.config import Settings
from app.extract.verify import verify_evidence_span
from app.formatting import parse_uuid
from app.ingest.embedding_cache import get_or_embed_claim
from app.judge import format_vector


class StaleTargetError(RuntimeError):
    """Raised when a commit targets a fact that is no longer live or conflicting."""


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
