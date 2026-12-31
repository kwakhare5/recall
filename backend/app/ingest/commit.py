from __future__ import annotations

from datetime import date
import json
import math
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from app.config import Settings
from app.db import has_v3_schema
from app.extract.verify import verify_evidence_span
from app.formatting import parse_uuid
from app.ingest.embedding_cache import (
    cache_key,
    embedding_cache,
    get_or_embed_claim,
    load_embedding_from_db,
    save_embedding_to_db,
)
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


def _rollback_stale(conn: psycopg.Connection) -> None:
    conn.rollback()
    raise StaleTargetError(
        "A target fact was already changed or killed. Refresh the card and try again."
    )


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
    has_kill = False

    for idx, proposal in enumerate(proposals):
        _source_id, message_id, *_ = validated[idx]
        message_ids.add(message_id)
        if proposal.judgment == "kill" and not proposal.keepBoth:
            has_kill = True
        if proposal.judgment in ("kill", "conflict", "confirm") and proposal.targetFactId:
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
    v3 = has_v3_schema(conn)

    with conn.cursor() as cur:
        for src_id_lock in sorted({v[0] for v in validated}, key=str):
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
                (str(card_id), str(src_id_lock)),
            )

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

        existing_claims: set[tuple[UUID, str]] = set()
        if message_ids:
            cur.execute(
                """
                SELECT source_message_id, LOWER(TRIM(claim))
                FROM facts
                WHERE card_id = %s
                  AND source_message_id = ANY(%s)
                """,
                (card_id, list(message_ids)),
            )
            for existing_msg_id, norm_claim in cur.fetchall():
                existing_claims.add((existing_msg_id, norm_claim))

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

        group_members: dict[UUID, set[UUID]] = {}
        if has_kill:
            kill_group_ids = {gid for gid in target_groups.values() if gid is not None}
            if kill_group_ids:
                cur.execute(
                    """
                    SELECT id, conflict_group_id
                    FROM facts
                    WHERE conflict_group_id = ANY(%s)
                      AND status <> 'dead'
                    FOR UPDATE
                    """,
                    (list(kill_group_ids),),
                )
                for member_id, member_gid in cur.fetchall():
                    group_members.setdefault(member_gid, set()).add(member_id)

        insert_ids: list[UUID] = []
        insert_source_ids: list[UUID] = []
        insert_message_ids: list[UUID] = []
        insert_claims: list[str] = []
        insert_lanes: list[str] = []
        insert_authors: list[str] = []
        insert_dates: list[date] = []
        insert_statuses: list[str] = []
        insert_quotes: list[str] = []
        insert_ev_starts: list[int | None] = []
        insert_ev_ends: list[int | None] = []
        insert_ev_verifieds: list[bool] = []
        insert_replaces_ids: list[UUID | None] = []
        insert_conflict_group_ids: list[UUID | None] = []
        insert_confirms_ids: list[UUID | None] = []
        insert_confidences: list[float | None] = []
        insert_embeddings: list[str] = []
        typed_updates: list[tuple[str, UUID, UUID | None, str | None, date | None]] = []
        audit_rows: list[tuple[UUID, str, str, str]] = []

        for idx, proposal in enumerate(proposals):
            source_id, message_id, fact_date, claim, lane, author = validated[idx]
            ev_start, ev_end, ev_verified = verify_evidence_span(
                msg_bodies[(source_id, message_id)],
                proposal.evidenceQuote,
            )

            target_uuid: UUID | None = None
            target_conflict_group: UUID | None = None
            if proposal.judgment in ("kill", "conflict", "confirm") and proposal.targetFactId:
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
                emb_key = cache_key(claim, settings)
                cached_vec = embedding_cache.get(emb_key)
                if cached_vec is None and v3:
                    cached_vec = load_embedding_from_db(conn, emb_key)
                    if cached_vec is not None:
                        embedding_cache.set(emb_key, cached_vec)
                if cached_vec is not None:
                    vec = cached_vec
                else:
                    vec = get_or_embed_claim(
                        claim=claim,
                        settings=settings,
                        http_client=http_client,
                    )
                    if v3:
                        save_embedding_to_db(conn, emb_key, vec)

            if (message_id, claim.lower()) in existing_claims:
                continue
            existing_claims.add((message_id, claim.lower()))

            fact_status = "live"
            replaces_fact_id: UUID | None = None
            conflict_group_id: UUID | None = None
            confirms_fact_id: UUID | None = None
            kill_target = False

            if proposal.judgment == "kill" and not proposal.keepBoth and target_uuid is not None:
                if target_statuses.get(target_uuid) not in ("live", "conflict"):
                    _rollback_stale(conn)
                replaces_fact_id = target_uuid
                kill_target = True
            elif proposal.judgment == "conflict" and target_uuid is not None:
                if target_statuses.get(target_uuid) not in ("live", "conflict"):
                    _rollback_stale(conn)
                fact_status = "conflict"
                conflict_group_id = target_conflict_group or uuid4()
            elif proposal.judgment == "confirm" and target_uuid is not None:
                if target_statuses.get(target_uuid) not in ("live", "conflict"):
                    _rollback_stale(conn)
                confirms_fact_id = target_uuid

            raw_conf = getattr(proposal, "confidence", None)
            confidence_val: float | None = None
            if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool):
                float_conf = float(raw_conf)
                if math.isfinite(float_conf):
                    confidence_val = max(0.0, min(1.0, float_conf))

            new_fact_id = uuid4()
            insert_ids.append(new_fact_id)
            insert_source_ids.append(source_id)
            insert_message_ids.append(message_id)
            insert_claims.append(claim)
            insert_lanes.append(lane)
            insert_authors.append(author)
            insert_dates.append(fact_date)
            insert_statuses.append(fact_status)
            insert_quotes.append(proposal.evidenceQuote)
            insert_ev_starts.append(ev_start)
            insert_ev_ends.append(ev_end)
            insert_ev_verifieds.append(ev_verified)
            insert_replaces_ids.append(replaces_fact_id)
            insert_conflict_group_ids.append(conflict_group_id)
            insert_confirms_ids.append(confirms_fact_id)
            insert_confidences.append(confidence_val)
            insert_embeddings.append(format_vector(vec))

            audit_rows.append(
                (
                    new_fact_id,
                    "created",
                    "ai",
                    json.dumps(
                        {
                            "judgment": proposal.judgment,
                            "target_fact_id": str(target_uuid) if target_uuid else None,
                            "evidence_verified": ev_verified,
                        }
                    ),
                )
            )

            target_groups[new_fact_id] = conflict_group_id
            target_statuses[new_fact_id] = fact_status
            if conflict_group_id is not None:
                group_members.setdefault(conflict_group_id, set()).add(new_fact_id)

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
                typed_updates.append(("kill", target_uuid, new_fact_id, killed_reason, fact_date))
                audit_rows.append(
                    (
                        target_uuid,
                        "killed",
                        "ai",
                        json.dumps({"killed_by_fact_id": str(new_fact_id), "reason": killed_reason}),
                    )
                )
                target_statuses[target_uuid] = "dead"
                target_groups[target_uuid] = None
                if target_conflict_group is not None:
                    members = group_members.get(target_conflict_group)
                    if members is not None:
                        members.discard(target_uuid)
                        if len(members) == 1:
                            survivor_id = next(iter(members))
                            members.clear()
                            target_groups[survivor_id] = None
                            target_statuses[survivor_id] = "live"
                            typed_updates.append(("promote", survivor_id, None, None, None))
                            audit_rows.append(
                                (
                                    survivor_id,
                                    "promoted",
                                    "ai",
                                    json.dumps({"previous_conflict_group_id": str(target_conflict_group)}),
                                )
                            )
            elif (
                fact_status == "conflict"
                and target_uuid is not None
                and conflict_group_id is not None
            ):
                typed_updates.append(("conflict", target_uuid, conflict_group_id, None, None))
                audit_rows.append(
                    (
                        target_uuid,
                        "conflicted",
                        "ai",
                        json.dumps({"conflict_group_id": str(conflict_group_id)}),
                    )
                )
                target_groups[target_uuid] = conflict_group_id
                target_statuses[target_uuid] = "conflict"
                group_members.setdefault(conflict_group_id, set()).add(target_uuid)
            elif confirms_fact_id is not None:
                typed_updates.append(("confirm", confirms_fact_id, new_fact_id, None, None))
                audit_rows.append(
                    (
                        confirms_fact_id,
                        "confirmed",
                        "ai",
                        json.dumps({"confirmed_by_fact_id": str(new_fact_id)}),
                    )
                )

        if v3:
            cur.execute(
                """
                INSERT INTO facts (
                    id,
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
                    confirms_fact_id,
                    confidence,
                    embedding_model,
                    embedding_dim,
                    embedding
                )
                SELECT
                    id,
                    %s,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    confirms_fact_id,
                    confidence,
                    %s,
                    %s,
                    embedding::vector
                FROM UNNEST(
                    %s::uuid[],
                    %s::uuid[],
                    %s::uuid[],
                    %s::text[],
                    %s::text[],
                    %s::text[],
                    %s::date[],
                    %s::text[],
                    %s::text[],
                    %s::int[],
                    %s::int[],
                    %s::bool[],
                    %s::uuid[],
                    %s::uuid[],
                    %s::uuid[],
                    %s::real[],
                    %s::text[]
                ) AS t(
                    id,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    confirms_fact_id,
                    confidence,
                    embedding
                )
                """,
                (
                    card_id,
                    settings.embedding_model,
                    settings.embedding_dim,
                    insert_ids,
                    insert_source_ids,
                    insert_message_ids,
                    insert_claims,
                    insert_lanes,
                    insert_authors,
                    insert_dates,
                    insert_statuses,
                    insert_quotes,
                    insert_ev_starts,
                    insert_ev_ends,
                    insert_ev_verifieds,
                    insert_replaces_ids,
                    insert_conflict_group_ids,
                    insert_confirms_ids,
                    insert_confidences,
                    insert_embeddings,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO facts (
                    id,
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
                SELECT
                    id,
                    %s,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    embedding::vector
                FROM UNNEST(
                    %s::uuid[],
                    %s::uuid[],
                    %s::uuid[],
                    %s::text[],
                    %s::text[],
                    %s::text[],
                    %s::date[],
                    %s::text[],
                    %s::text[],
                    %s::int[],
                    %s::int[],
                    %s::bool[],
                    %s::uuid[],
                    %s::uuid[],
                    %s::text[]
                ) AS t(
                    id,
                    source_id,
                    source_message_id,
                    claim,
                    lane,
                    author,
                    fact_date,
                    status,
                    evidence_quote,
                    evidence_start,
                    evidence_end,
                    evidence_verified,
                    replaces_fact_id,
                    conflict_group_id,
                    embedding
                )
                """,
                (
                    card_id,
                    insert_ids,
                    insert_source_ids,
                    insert_message_ids,
                    insert_claims,
                    insert_lanes,
                    insert_authors,
                    insert_dates,
                    insert_statuses,
                    insert_quotes,
                    insert_ev_starts,
                    insert_ev_ends,
                    insert_ev_verifieds,
                    insert_replaces_ids,
                    insert_conflict_group_ids,
                    insert_embeddings,
                ),
            )

        for op, target_uuid, ref_uuid, reason, killed_on_date in typed_updates:
            if op == "kill":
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
                    (ref_uuid, reason, killed_on_date, target_uuid),
                )
                if cur.rowcount == 0:
                    _rollback_stale(conn)
            elif op == "promote":
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'live',
                        conflict_group_id = NULL
                    WHERE id = %s
                      AND status = 'conflict'
                    """,
                    (target_uuid,),
                )
            elif op == "conflict":
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'conflict',
                        conflict_group_id = %s
                    WHERE id = %s
                      AND status IN ('live', 'conflict')
                    """,
                    (ref_uuid, target_uuid),
                )
                if cur.rowcount == 0:
                    _rollback_stale(conn)
            elif op == "confirm" and v3:
                cur.execute(
                    """
                    UPDATE facts
                    SET confirmed_count = confirmed_count + 1,
                        last_confirmed_at = now()
                    WHERE id = %s
                      AND status IN ('live', 'conflict')
                    """,
                    (target_uuid,),
                )
                if cur.rowcount == 0:
                    _rollback_stale(conn)

        if v3 and audit_rows:
            cur.execute(
                """
                INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail)
                SELECT fact_id, %s, event_type, actor, detail::jsonb
                FROM UNNEST(%s::uuid[], %s::text[], %s::text[], %s::text[])
                    AS t(fact_id, event_type, actor, detail)
                """,
                (
                    card_id,
                    [r[0] for r in audit_rows],
                    [r[1] for r in audit_rows],
                    [r[2] for r in audit_rows],
                    [r[3] for r in audit_rows],
                ),
            )

    conn.commit()
