from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db
from app.config import Settings
from app.db import connect
from app.main import create_app

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _make_client(conn: psycopg.Connection) -> TestClient:
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
    )
    app = create_app(settings=settings, db_ping=lambda: None)

    def _override_db() -> Iterator[psycopg.Connection]:
        yield conn

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app)


def test_app_lifespan_opens_and_closes_db_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        database_url="postgresql://user:pass@127.0.0.1:1/recall",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
    )
    assert create_app(settings=settings, db_ping=lambda: None).state.db_pool is None

    monkeypatch.setattr("app.main._ping_database", lambda _pool: None)
    app = create_app(settings=settings)
    pool = app.state.db_pool
    assert pool.kwargs.get("prepare_threshold") is None
    assert pool.closed is True

    with TestClient(app) as client:
        assert pool.closed is False
        assert client.get("/health").status_code == 200

    assert pool.closed is True


def test_cards_create_list_detail_and_404() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        # Prevent route commit() from persisting test data.
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            client = _make_client(conn)
            tag = uuid4().hex[:8]

            create_resp = client.post(
                "/cards",
                json={"name": f"Auth card {tag}", "subtitle": "session rules"},
            )
            assert create_resp.status_code == 201
            created = create_resp.json()
            assert created["name"] == f"Auth card {tag}"
            assert created["subtitle"] == "session rules"
            assert created["summary"] == ""
            assert created["lastQuote"]["sourceId"] == ""

            list_resp = client.get("/cards")
            assert list_resp.status_code == 200
            cards = list_resp.json()
            assert any(c["id"] == created["id"] for c in cards)

            detail_resp = client.get(f"/cards/{created['id']}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert detail["card"]["id"] == created["id"]
            assert detail["sources"] == []
            assert detail["facts"] == []

            assert client.get("/cards/not-a-uuid").status_code == 404
            assert client.get(f"/cards/{uuid4()}").status_code == 404
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_resolve_conflict_marks_winner_live_and_loser_dead() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'conflict test') RETURNING id",
                    (f"conflict-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body)
                    VALUES (%s, 'call_note', 'Standup', '@maya', %s, NULL, 'Deploy Friday vs freeze')
                    RETURNING id
                    """,
                    (card_id, date(2026, 1, 13)),
                )
                source_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    VALUES (%s, 'raw', '@maya', %s, 'Deploy Friday vs freeze')
                    RETURNING id
                    """,
                    (source_id, datetime(2026, 1, 13, tzinfo=timezone.utc)),
                )
                msg_id = cur.fetchone()[0]

                group_id = uuid4()
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Deploy on Friday', 'deploy', '@sam', %s,
                            'conflict', 'Deploy Friday', 0, 13, true, %s)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 10), group_id),
                )
                loser_id = str(cur.fetchone()[0])

                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Freeze deploys until Monday', 'deploy', '@maya', %s,
                            'conflict', 'freeze', 17, 23, true, %s)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 13), group_id),
                )
                winner_id = str(cur.fetchone()[0])

            client = _make_client(conn)

            # Missing group -> 404
            assert (
                client.post(f"/conflicts/{uuid4()}/resolve", json={"winnerFactId": winner_id}).status_code
                == 404
            )
            # Winner outside group -> 400
            assert (
                client.post(f"/conflicts/{group_id}/resolve", json={"winnerFactId": str(uuid4())}).status_code
                == 400
            )

            resp = client.post(
                f"/conflicts/{group_id}/resolve",
                json={"winnerFactId": winner_id},
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["card"]["summary"] == "Freeze deploys until Monday"
            assert payload["card"]["lastQuote"]["sourceId"] == str(source_id)

            by_id = {f["id"]: f for f in payload["facts"]}
            assert by_id[winner_id]["status"] == "live"
            assert by_id[winner_id]["resolvedBy"] == "human"
            assert "conflictGroupId" not in by_id[winner_id]

            assert by_id[loser_id]["status"] == "dead"
            assert by_id[loser_id]["killedByFactId"] == winner_id
            assert by_id[loser_id]["resolvedBy"] == "human"
            assert by_id[loser_id]["killedReason"] == "resolved by human"
            assert by_id[loser_id]["killedOnDate"] == "2026-01-13"
            assert "conflictGroupId" not in by_id[loser_id]
            assert "killedDateLabel" in by_id[loser_id]
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_get_card_live_filters_lanes_conflicts_and_optional_dead() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'live test') RETURNING id",
                    (f"live-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body)
                    VALUES (%s, 'github_pr', 'PR #42', '@maya', %s, %s, 'Use cookies. Freeze deploys.')
                    RETURNING id
                    """,
                    (card_id, date(2026, 1, 14), "https://github.com/acme/repo/pull/42"),
                )
                source_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    VALUES (%s, 'raw', '@maya', %s, 'Use cookies. Freeze deploys.')
                    RETURNING id
                    """,
                    (source_id, datetime(2026, 1, 14, tzinfo=timezone.utc)),
                )
                msg_id = cur.fetchone()[0]

                # Live fact (auth)
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified
                    )
                    VALUES (%s, %s, %s, 'Use session cookies', 'auth', '@maya', %s,
                            'live', 'Use cookies', 0, 11, true)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 14)),
                )
                live_id = str(cur.fetchone()[0])

                # Dead fact (auth)
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        killed_by_fact_id, killed_at, resolved_by, killed_reason, killed_on_date
                    )
                    VALUES (%s, %s, %s, 'Use JWTs', 'auth', '@sam', %s,
                            'dead', 'Use cookies', 0, 11, true, %s, now(), 'ai',
                            'replaced by session cookies', %s)
                    RETURNING id
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 3), live_id, date(2026, 1, 14)),
                )
                dead_id = str(cur.fetchone()[0])

                # Conflict group (deploy)
                group_id = uuid4()
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Freeze deploys', 'deploy', '@maya', %s,
                            'conflict', 'Freeze deploys', 13, 27, true, %s)
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 14), group_id),
                )
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Deploy Friday', 'deploy', '@sam', %s,
                            'conflict', 'Freeze deploys', 13, 27, true, %s)
                    """,
                    (card_id, source_id, msg_id, date(2026, 1, 10), group_id),
                )

            client = _make_client(conn)

            assert client.get("/cards/not-a-uuid/live").status_code == 404
            assert client.get(f"/cards/{uuid4()}/live").status_code == 404

            resp = client.get(f"/cards/{card_id}/live")
            assert resp.status_code == 200
            body = resp.json()
            assert body["cardId"] == str(card_id)
            assert "dead" not in body
            assert [f["id"] for f in body["live"]] == [live_id]
            assert body["live"][0]["sourceId"] == str(source_id)
            assert body["live"][0]["sourceUrl"] == "https://github.com/acme/repo/pull/42"
            assert body["live"][0]["evidenceQuote"] == "Use cookies"
            assert body["live"][0]["evidenceVerified"] is True
            assert len(body["conflicts"]) == 1
            assert body["conflicts"][0]["conflictGroupId"] == str(group_id)
            assert len(body["conflicts"][0]["facts"]) == 2

            # Card detail includes kill provenance on dead facts only
            detail = client.get(f"/cards/{card_id}").json()
            detail_by_id = {f["id"]: f for f in detail["facts"]}
            assert detail_by_id[dead_id]["killedReason"] == "replaced by session cookies"
            assert detail_by_id[dead_id]["killedOnDate"] == "2026-01-14"
            assert "killedReason" not in detail_by_id[live_id]
            assert "killedOnDate" not in detail_by_id[live_id]

            # Include dead
            with_dead = client.get(f"/cards/{card_id}/live?include_dead=true").json()
            assert [f["id"] for f in with_dead["dead"]] == [dead_id]
            assert with_dead["dead"][0]["killedByFactId"] == live_id
            assert "killedDateLabel" in with_dead["dead"][0]
            assert with_dead["dead"][0]["killedReason"] == "replaced by session cookies"
            assert with_dead["dead"][0]["killedOnDate"] == "2026-01-14"
            assert "killedReason" not in with_dead["live"][0]
            assert "killedOnDate" not in with_dead["live"][0]

            # Filter by lane (case-insensitive + trimmed)
            auth_only = client.get(f"/cards/{card_id}/live?lane=%20AUTH%20&include_dead=true").json()
            assert [f["id"] for f in auth_only["live"]] == [live_id]
            assert auth_only["conflicts"] == []
            assert [f["id"] for f in auth_only["dead"]] == [dead_id]
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
