from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db, get_http_client
from app.api.facts import router as facts_router
from app.config import Settings
from app.db import connect, has_v3_schema
from app.ingest.embedding_cache import embedding_cache
from app.main import create_app

ENV_PATH = Path(os.getenv("DOTENV_PATH") or (Path(__file__).resolve().parent.parent / ".env"))


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _basis_vec(index: int, dim: int = 1536) -> list[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def _make_client(
    conn: psycopg.Connection,
    http_client: httpx.Client | None = None,
) -> TestClient:
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
    )
    app = create_app(settings=settings, db_ping=lambda: None)
    app.include_router(facts_router)

    def _override_db() -> Iterator[psycopg.Connection]:
        yield conn

    app.dependency_overrides[get_db] = _override_db
    if http_client is not None:

        def _override_http() -> httpx.Client:
            return http_client

        app.dependency_overrides[get_http_client] = _override_http
    return TestClient(app)


def _mock_embed_client(embed_calls: list[str] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            requests = req_body.get("requests")
            if isinstance(requests, list):
                if embed_calls is not None:
                    for item in requests:
                        parts = item.get("content", {}).get("parts", [])
                        if parts:
                            embed_calls.append(parts[0].get("text", ""))
                return httpx.Response(
                    200,
                    json={"embeddings": [{"values": _basis_vec(2)} for _ in requests]},
                )
            if embed_calls is not None:
                parts = req_body.get("content", {}).get("parts", [])
                if parts:
                    embed_calls.append(parts[0].get("text", ""))
            return httpx.Response(200, json={"embedding": {"values": _basis_vec(2)}})
        return httpx.Response(500, json={"error": "unexpected upstream call"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _seed_card_and_source(
    cur: psycopg.Cursor[object],
    *,
    body: str = "Use Redis for sessions. Keep TTL at 7 days.",
) -> tuple[UUID, UUID, UUID]:
    cur.execute(
        "INSERT INTO cards (name, subtitle) VALUES (%s, 'facts test') RETURNING id",
        (f"facts-{uuid4().hex[:8]}",),
    )
    card_id = cur.fetchone()[0]
    cur.execute(
        """
        INSERT INTO sources (card_id, kind, title, author, date, url, body)
        VALUES (%s, 'call_note', 'Standup', '@maya', %s, NULL, %s)
        RETURNING id
        """,
        (card_id, date(2026, 1, 15), body),
    )
    source_id = cur.fetchone()[0]
    cur.execute(
        """
        INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
        VALUES (%s, 'raw', '@maya', %s, %s)
        RETURNING id
        """,
        (source_id, datetime(2026, 1, 15, tzinfo=timezone.utc), body),
    )
    msg_id = cur.fetchone()[0]
    return card_id, source_id, msg_id


def _insert_fact(
    cur: psycopg.Cursor[object],
    *,
    card_id: UUID,
    source_id: UUID,
    msg_id: UUID,
    claim: str,
    lane: str = "auth",
    author: str = "@maya",
    fact_date: date = date(2026, 1, 15),
    status: str = "live",
    evidence_quote: str = "Use Redis for sessions.",
    evidence_start: int = 0,
    evidence_end: int = 23,
    evidence_verified: bool = True,
    replaces_fact_id: UUID | None = None,
    conflict_group_id: UUID | None = None,
    killed_by_fact_id: UUID | None = None,
    resolved_by: str | None = None,
    killed_reason: str | None = None,
    killed_on_date: date | None = None,
) -> UUID:
    cur.execute(
        """
        INSERT INTO facts (
            card_id, source_id, source_message_id, claim, lane, author, date,
            status, evidence_quote, evidence_start, evidence_end, evidence_verified,
            replaces_fact_id, conflict_group_id, killed_by_fact_id, killed_at,
            resolved_by, killed_reason, killed_on_date
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, CASE WHEN %s = 'dead' THEN now() ELSE NULL END,
            %s, %s, %s
        )
        RETURNING id
        """,
        (
            card_id,
            source_id,
            msg_id,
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
            killed_by_fact_id,
            status,
            resolved_by,
            killed_reason,
            killed_on_date,
        ),
    )
    return cur.fetchone()[0]


def _insert_audit(
    cur: psycopg.Cursor[object],
    *,
    fact_id: UUID,
    card_id: UUID,
    event_type: str,
    actor: str,
    detail: dict[str, object],
    seconds_ago: int = 60,
) -> UUID:
    cur.execute(
        """
        INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
        VALUES (%s, %s, %s, %s, %s::jsonb, now() - make_interval(secs => %s))
        RETURNING id
        """,
        (fact_id, card_id, event_type, actor, json.dumps(detail), seconds_ago),
    )
    return cur.fetchone()[0]


def _audit_events(cur: psycopg.Cursor[object], fact_id: UUID) -> list[tuple[str, str, dict[str, object]]]:
    cur.execute(
        """
        SELECT event_type, actor, detail
        FROM facts_audit
        WHERE fact_id = %s
        ORDER BY created_at ASC, id ASC
        """,
        (fact_id,),
    )
    return [(r[0], r[1], r[2]) for r in cur.fetchall()]


def test_kill_live_fact_and_conflict_promotion() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            v3 = has_v3_schema(conn)
            with conn.cursor() as cur:
                card_id, source_id, msg_id = _seed_card_and_source(cur)
                live_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Use Redis for sessions",
                )
                group_id = uuid4()
                c1_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Keep TTL at 7 days",
                    lane="sessions",
                    status="conflict",
                    conflict_group_id=group_id,
                )
                c2_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Keep TTL at 14 days",
                    lane="sessions",
                    status="conflict",
                    conflict_group_id=group_id,
                )

            client = _make_client(conn)

            # Invalid UUID and missing UUID -> 404.
            assert client.post("/facts/not-a-uuid/kill", json={}).status_code == 404
            assert client.post(f"/facts/{uuid4()}/kill", json={}).status_code == 404

            # Kill live fact with custom reason.
            resp = client.post(
                f"/facts/{live_id}/kill",
                json={"reason": "no longer true"},
            )
            assert resp.status_code == 200
            by_id = {f["id"]: f for f in resp.json()["facts"]}
            killed = by_id[str(live_id)]
            assert killed["status"] == "dead"
            assert "killedByFactId" not in killed
            assert killed["resolvedBy"] == "human"
            assert killed["killedReason"] == "no longer true"
            assert killed["killedOnDate"] == datetime.now(timezone.utc).date().isoformat()

            # Double kill -> 409.
            assert client.post(f"/facts/{live_id}/kill", json={}).status_code == 409

            # Kill one conflict member -> lone survivor promoted to live.
            c_resp = client.post(f"/facts/{c1_id}/kill", json={})
            assert c_resp.status_code == 200
            c_by_id = {f["id"]: f for f in c_resp.json()["facts"]}
            assert c_by_id[str(c1_id)]["status"] == "dead"
            assert c_by_id[str(c1_id)]["killedReason"] == "retracted by human"
            assert "conflictGroupId" not in c_by_id[str(c1_id)]
            assert c_by_id[str(c2_id)]["status"] == "live"
            assert "conflictGroupId" not in c_by_id[str(c2_id)]

            if v3:
                with conn.cursor() as cur:
                    live_events = _audit_events(cur, live_id)
                    assert live_events[-1][0] == "retracted"
                    assert live_events[-1][1] == "human"
                    assert live_events[-1][2]["reason"] == "no longer true"
                    assert live_events[-1][2]["previous_status"] == "live"
                    assert live_events[-1][2]["previous_conflict_group_id"] is None

                    c1_events = _audit_events(cur, c1_id)
                    assert c1_events[-1][0] == "retracted"
                    assert c1_events[-1][1] == "human"
                    assert c1_events[-1][2]["previous_status"] == "conflict"
                    assert c1_events[-1][2]["previous_conflict_group_id"] == str(group_id)

                    c2_events = _audit_events(cur, c2_id)
                    assert c2_events[-1][0] == "promoted"
                    assert c2_events[-1][1] == "human"
                    assert c2_events[-1][2]["previous_conflict_group_id"] == str(group_id)
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_edit_fact_is_append_only_and_rejects_dead_fact() -> None:
    url = _get_database_url()
    embedding_cache.clear()
    embed_calls: list[str] = []
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http = _mock_embed_client(embed_calls)
        try:
            v3 = has_v3_schema(conn)
            with conn.cursor() as cur:
                card_id, source_id, msg_id = _seed_card_and_source(cur)
                old_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Use Redis for sessions",
                    lane="auth",
                    evidence_quote="Use Redis for sessions.",
                    evidence_start=0,
                    evidence_end=23,
                    evidence_verified=True,
                )

            client = _make_client(conn, http_client=mock_http)

            # Invalid / whitespace claim -> 400; missing -> 404.
            assert client.post(f"/facts/{old_id}/edit", json={"claim": "   "}).status_code == 400
            assert client.post("/facts/not-a-uuid/edit", json={"claim": "new"}).status_code == 404
            assert client.post(f"/facts/{uuid4()}/edit", json={"claim": "new"}).status_code == 404

            edited_claim = f"Use Redis cluster for sessions {uuid4().hex[:6]}"
            resp = client.post(
                f"/facts/{old_id}/edit",
                json={"claim": edited_claim, "lane": " Sessions "},
            )
            assert resp.status_code == 200
            assert edited_claim in embed_calls

            facts = resp.json()["facts"]
            by_id = {f["id"]: f for f in facts}
            old_fact = by_id[str(old_id)]
            new_fact = next(f for f in facts if f.get("replacesFactId") == str(old_id))

            assert new_fact["claim"] == edited_claim
            assert new_fact["lane"] == "sessions"
            assert new_fact["status"] == "live"
            assert new_fact["sourceId"] == str(source_id)
            assert new_fact["evidenceQuote"] == "Use Redis for sessions."
            assert new_fact["evidenceStart"] == 0
            assert new_fact["evidenceEnd"] == 23
            assert new_fact["evidenceVerified"] is True

            assert old_fact["status"] == "dead"
            assert old_fact["killedByFactId"] == new_fact["id"]
            assert old_fact["killedReason"] == "edited by human"
            assert old_fact["resolvedBy"] == "human"

            # Editing a dead fact -> 409.
            assert (
                client.post(f"/facts/{old_id}/edit", json={"claim": "again"}).status_code == 409
            )

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT source_message_id, embedding IS NOT NULL FROM facts WHERE id = %s",
                    (UUID(new_fact["id"]),),
                )
                msg_check, has_embedding = cur.fetchone()
                assert msg_check == msg_id
                assert has_embedding is True

                if v3:
                    new_events = _audit_events(cur, UUID(new_fact["id"]))
                    assert new_events[-1] == (
                        "created",
                        "human",
                        {"edited_from_fact_id": str(old_id)},
                    )
                    old_events = _audit_events(cur, old_id)
                    assert old_events[-1][0] == "killed"
                    assert old_events[-1][1] == "human"
                    assert old_events[-1][2]["killed_by_fact_id"] == new_fact["id"]
                    assert old_events[-1][2]["reason"] == "edited by human"
                    assert old_events[-1][2]["previous_status"] == "live"
        finally:
            mock_http.close()
            embedding_cache.clear()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_undo_ai_killed_and_second_undo_returns_409() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        if not has_v3_schema(conn):
            pytest.skip("migration 0003 required for undo tests")
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                card_id, source_id, msg_id = _seed_card_and_source(cur)
                killer_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Use Postgres for sessions",
                )
                victim_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Use Redis for sessions",
                    status="dead",
                    killed_by_fact_id=killer_id,
                    resolved_by="ai",
                    killed_reason="superseded",
                    killed_on_date=date(2026, 1, 15),
                )
                kill_event_id = _insert_audit(
                    cur,
                    fact_id=victim_id,
                    card_id=card_id,
                    event_type="killed",
                    actor="ai",
                    detail={"killed_by_fact_id": str(killer_id), "reason": "superseded"},
                    seconds_ago=60,
                )

            client = _make_client(conn)

            assert client.post("/facts/not-a-uuid/undo").status_code == 404
            assert client.post(f"/facts/{uuid4()}/undo").status_code == 404

            resp = client.post(f"/facts/{victim_id}/undo")
            assert resp.status_code == 200
            by_id = {f["id"]: f for f in resp.json()["facts"]}
            restored = by_id[str(victim_id)]
            assert restored["status"] == "live"
            assert "killedByFactId" not in restored
            assert "killedReason" not in restored
            assert "killedOnDate" not in restored
            assert "resolvedBy" not in restored

            with conn.cursor() as cur:
                events = _audit_events(cur, victim_id)
                assert events[-1][0] == "undone"
                assert events[-1][1] == "human"
                assert events[-1][2]["undone_event_id"] == str(kill_event_id)
                assert events[-1][2]["undone_event_type"] == "killed"

            # Second undo -> 409 because latest audit event is human 'undone'.
            assert client.post(f"/facts/{victim_id}/undo").status_code == 409
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_undo_ai_created_kill_conflict_and_diverged_409() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        if not has_v3_schema(conn):
            pytest.skip("migration 0003 required for undo tests")
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                card_id, source_id, msg_id = _seed_card_and_source(cur)

                # Case 1: AI created fact with judgment='kill' kills victim.
                victim_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Old session rule",
                    status="dead",
                    resolved_by="ai",
                    killed_reason="replaced",
                    killed_on_date=date(2026, 1, 15),
                )
                created_killer_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="New session rule",
                    replaces_fact_id=victim_id,
                )
                cur.execute(
                    "UPDATE facts SET killed_by_fact_id = %s WHERE id = %s",
                    (created_killer_id, victim_id),
                )
                _insert_audit(
                    cur,
                    fact_id=created_killer_id,
                    card_id=card_id,
                    event_type="created",
                    actor="ai",
                    detail={
                        "judgment": "kill",
                        "target_fact_id": str(victim_id),
                        "evidence_verified": True,
                    },
                    seconds_ago=60,
                )
                _insert_audit(
                    cur,
                    fact_id=victim_id,
                    card_id=card_id,
                    event_type="killed",
                    actor="ai",
                    detail={"killed_by_fact_id": str(created_killer_id)},
                    seconds_ago=60,
                )

                # Case 2: AI created conflict member -> undo promotes lone survivor.
                group_id = uuid4()
                created_conflict_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="TTL is 30 days",
                    lane="sessions",
                    status="conflict",
                    conflict_group_id=group_id,
                )
                survivor_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="TTL is 7 days",
                    lane="sessions",
                    status="conflict",
                    conflict_group_id=group_id,
                )
                _insert_audit(
                    cur,
                    fact_id=created_conflict_id,
                    card_id=card_id,
                    event_type="created",
                    actor="ai",
                    detail={"judgment": "conflict", "target_fact_id": str(survivor_id)},
                    seconds_ago=60,
                )

                # Case 3: AI created fact replaced by a newer fact -> 409.
                replaced_created_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Superseded AI fact",
                )
                _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Newer replacement fact",
                    replaces_fact_id=replaced_created_id,
                )
                _insert_audit(
                    cur,
                    fact_id=replaced_created_id,
                    card_id=card_id,
                    event_type="created",
                    actor="ai",
                    detail={"judgment": "unrelated", "target_fact_id": None},
                    seconds_ago=60,
                )

                # Case 4: State diverged (killed_by_fact_id doesn't match audit detail) -> 409.
                other_killer_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Other killer",
                )
                diverged_victim_id = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=source_id,
                    msg_id=msg_id,
                    claim="Diverged victim",
                    status="dead",
                    killed_by_fact_id=other_killer_id,
                    resolved_by="ai",
                )
                _insert_audit(
                    cur,
                    fact_id=diverged_victim_id,
                    card_id=card_id,
                    event_type="killed",
                    actor="ai",
                    detail={"killed_by_fact_id": str(uuid4())},
                    seconds_ago=60,
                )

            client = _make_client(conn)

            # Case 1 assertions: never deleted, marked dead, victim restored.
            r1 = client.post(f"/facts/{created_killer_id}/undo")
            assert r1.status_code == 200
            by_id_1 = {f["id"]: f for f in r1.json()["facts"]}
            assert str(created_killer_id) in by_id_1
            assert by_id_1[str(created_killer_id)]["status"] == "dead"
            assert "killedByFactId" not in by_id_1[str(created_killer_id)]
            assert by_id_1[str(created_killer_id)]["killedReason"] == "undone by human"
            assert by_id_1[str(created_killer_id)]["resolvedBy"] == "human"
            assert by_id_1[str(victim_id)]["status"] == "live"
            assert "killedByFactId" not in by_id_1[str(victim_id)]

            with conn.cursor() as cur:
                assert _audit_events(cur, created_killer_id)[-1][0] == "undone"
                assert _audit_events(cur, victim_id)[-1][0] == "undone"

            # Case 2 assertions: conflict member marked dead, lone survivor promoted.
            r2 = client.post(f"/facts/{created_conflict_id}/undo")
            assert r2.status_code == 200
            by_id_2 = {f["id"]: f for f in r2.json()["facts"]}
            assert by_id_2[str(created_conflict_id)]["status"] == "dead"
            assert by_id_2[str(survivor_id)]["status"] == "live"
            assert "conflictGroupId" not in by_id_2[str(survivor_id)]
            with conn.cursor() as cur:
                assert _audit_events(cur, survivor_id)[-1][0] == "promoted"

            # Case 3 assertions: replaced created fact -> 409.
            assert client.post(f"/facts/{replaced_created_id}/undo").status_code == 409

            # Case 4 assertions: diverged killed_by_fact_id -> 409.
            assert client.post(f"/facts/{diverged_victim_id}/undo").status_code == 409
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_undo_conflict_kill_confirm_and_can_undo_flag() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'undo extra') RETURNING id",
                    (f"undo-extra-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body)
                    VALUES (%s, 'call_note', 'Notes', '@maya', %s, NULL, 'Alpha. Beta. Gamma.')
                    RETURNING id
                    """,
                    (card_id, date(2026, 1, 10)),
                )
                source_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    VALUES (%s, 'raw', '@maya', %s, 'Alpha. Beta. Gamma.')
                    RETURNING id
                    """,
                    (source_id, datetime(2026, 1, 10, tzinfo=timezone.utc)),
                )
                msg_id = cur.fetchone()[0]

                # 1. AI-created live fact with confirm target -> undo decrements confirmed_count.
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        confirmed_count
                    )
                    VALUES (%s, %s, %s, 'Base confirmed claim', 'core', '@maya', %s,
                            'live', 'Alpha.', 0, 6, true, 1)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 10)),
                )
                base_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        confirms_fact_id
                    )
                    VALUES (%s, %s, %s, 'Confirms base claim', 'core', '@sam', %s,
                            'live', 'Alpha.', 0, 6, true, %s)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 11), base_id),
                )
                confirm_fact_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
                    VALUES (%s, %s, 'created', 'ai', %s::jsonb, clock_timestamp())
                    """,
                    (
                        confirm_fact_id,
                        card_id,
                        json.dumps({"judgment": "confirm", "target_fact_id": str(base_id)}),
                    ),
                )

                # 2. Conflict group where AI killed member A and auto-promoted survivor B.
                gid = uuid4()
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified
                    )
                    VALUES (%s, %s, %s, 'Survivor B', 'deploy', '@sam', %s,
                            'live', 'Beta.', 7, 12, true)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 10)),
                )
                survivor_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified
                    )
                    VALUES (%s, %s, %s, 'Killer C', 'deploy', '@alex', %s,
                            'live', 'Gamma.', 13, 19, true)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 12)),
                )
                killer_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        killed_by_fact_id, killed_at, resolved_by
                    )
                    VALUES (%s, %s, %s, 'Victim A', 'deploy', '@maya', %s,
                            'dead', 'Beta.', 7, 12, true, %s, now(), 'ai')
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 9), killer_id),
                )
                victim_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
                    VALUES (%s, %s, 'promoted', 'ai', %s::jsonb, clock_timestamp())
                    """,
                    (
                        survivor_id,
                        card_id,
                        json.dumps({"previous_conflict_group_id": str(gid)}),
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail, created_at)
                    VALUES (%s, %s, 'killed', 'ai', %s::jsonb, clock_timestamp())
                    """,
                    (
                        victim_id,
                        card_id,
                        json.dumps(
                            {
                                "killed_by_fact_id": str(killer_id),
                                "reason": "replaced",
                                "previous_status": "conflict",
                                "previous_conflict_group_id": str(gid),
                            }
                        ),
                    ),
                )

            client = _make_client(conn)
            detail_before = client.get(f"/cards/{card_id}").json()
            by_id_before = {f["id"]: f for f in detail_before["facts"]}
            assert by_id_before[str(confirm_fact_id)]["canUndo"] is True
            assert by_id_before[str(victim_id)]["canUndo"] is True
            assert by_id_before[str(base_id)]["canUndo"] is False
            assert by_id_before[str(survivor_id)]["canUndo"] is False

            # Undo AI confirm -> marks confirm fact dead and decrements confirmed_count.
            r_confirm = client.post(f"/facts/{confirm_fact_id}/undo")
            assert r_confirm.status_code == 200
            with conn.cursor() as cur:
                cur.execute("SELECT confirmed_count FROM facts WHERE id = %s", (base_id,))
                assert cur.fetchone()[0] == 0

            # Undo AI kill of conflict member -> re-forms conflict group with promoted survivor.
            r_victim = client.post(f"/facts/{victim_id}/undo")
            assert r_victim.status_code == 200
            by_id_after = {f["id"]: f for f in r_victim.json()["facts"]}
            assert by_id_after[str(victim_id)]["status"] == "conflict"
            assert by_id_after[str(victim_id)]["conflictGroupId"] == str(gid)
            assert by_id_after[str(victim_id)]["canUndo"] is False
            assert by_id_after[str(survivor_id)]["status"] == "conflict"
            assert by_id_after[str(survivor_id)]["conflictGroupId"] == str(gid)
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
