from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from app.api.serializers import format_date_label, parse_uuid
from app.config import Settings
from app.extract.client import extract_facts
from app.extract.verify import verify_evidence_span
from app.ingest.service import StoredMessage
from app.judge import embed_text, find_candidate_facts, format_vector, judge_fact


def build_proposals(
    conn: psycopg.Connection,
    *,
    card_id: UUID,
    source_id: str,
    source_label: str,
    new_messages: list[StoredMessage],
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Extract candidate Facts from new messages, retrieve neighbors, and judge each one."""
    candidates = extract_facts(
        new_messages,
        api_key=settings.chat_api_key,
        model=settings.extraction_model,
        api_url=settings.chat_api_url,
        client=http_client,
    )

    proposals: list[dict[str, Any]] = []
    for candidate in candidates:
        vec = embed_text(
            candidate.claim,
            api_key=settings.gemini_api_key,
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            client=http_client,
        )
        neighbors = find_candidate_facts(
            conn,
            card_id=str(card_id),
            embedding=vec,
        )
        judgment = judge_fact(
            claim=candidate.claim,
            author=candidate.author,
            date=candidate.date,
            candidates=neighbors,
            api_key=settings.chat_api_key,
            model=settings.judgment_model,
            api_url=settings.chat_api_url,
            client=http_client,
        )

        target_neighbor = next(
            (n for n in neighbors if n.id == judgment.target_fact_id),
            None,
        )
        try:
            date_label = format_date_label(date.fromisoformat(candidate.date))
        except ValueError:
            date_label = candidate.date

        item: dict[str, Any] = {
            "id": str(uuid4()),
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

        proposals.append(item)

    return proposals


def commit_accepted_proposals(
    conn: psycopg.Connection,
    *,
    card_id: UUID,
    proposals: list[Any],
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> None:
    """Persist accepted proposals with server-side verbatim span verification.

    Raises ValueError on invalid proposal references or fields.
    """
    with conn.cursor() as cur:
        for proposal in proposals:
            source_id = parse_uuid(proposal.sourceId)
            message_id = parse_uuid(proposal.sourceMessageId)
            if source_id is None or message_id is None:
                raise ValueError("Invalid sourceId or sourceMessageId")

            cur.execute(
                """
                SELECT sm.body
                FROM source_messages sm
                JOIN sources s ON s.id = sm.source_id
                WHERE sm.id = %s
                  AND sm.source_id = %s
                  AND s.card_id = %s
                """,
                (message_id, source_id, card_id),
            )
            msg_row = cur.fetchone()
            if msg_row is None:
                raise ValueError("sourceMessageId does not belong to this source and card")

            ev_start, ev_end, ev_verified = verify_evidence_span(msg_row[0], proposal.evidenceQuote)
            try:
                fact_date = date.fromisoformat(proposal.date.strip())
            except ValueError as exc:
                raise ValueError(f"Invalid ISO date: {proposal.date}") from exc

            claim = proposal.claim.strip()
            lane = proposal.lane.strip().lower()
            author = proposal.author.strip()
            if not claim or not lane or not author:
                raise ValueError("claim, lane, and author are required")

            target_uuid: UUID | None = None
            target_conflict_group: UUID | None = None
            if proposal.judgment in ("kill", "conflict") and proposal.targetFactId:
                parsed_target = parse_uuid(proposal.targetFactId)
                if parsed_target is None:
                    raise ValueError("Invalid targetFactId")
                cur.execute(
                    """
                    SELECT id, conflict_group_id
                    FROM facts
                    WHERE id = %s
                      AND card_id = %s
                    """,
                    (parsed_target, card_id),
                )
                target_row = cur.fetchone()
                if target_row is None:
                    raise ValueError("targetFactId does not belong to this card")
                target_uuid = target_row[0]
                target_conflict_group = target_row[1]

            vec = embed_text(
                claim,
                api_key=settings.gemini_api_key,
                model=settings.embedding_model,
                output_dimensionality=settings.embedding_dim,
                client=http_client,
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
            new_fact_id = cur.fetchone()[0]

            if kill_target and target_uuid is not None:
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'dead',
                        conflict_group_id = NULL,
                        killed_by_fact_id = %s,
                        killed_at = now(),
                        resolved_by = 'ai'
                    WHERE id = %s
                    """,
                    (new_fact_id, target_uuid),
                )
            elif fact_status == "conflict" and target_uuid is not None and conflict_group_id is not None:
                cur.execute(
                    """
                    UPDATE facts
                    SET status = 'conflict',
                        conflict_group_id = %s
                    WHERE id = %s
                    """,
                    (conflict_group_id, target_uuid),
                )

    conn.commit()
