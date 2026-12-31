from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api import get_db
from app.api.serializers import _serialize_card_row, fetch_card_detail
from app.config import Settings
from app.ingest.service import PreparedIngest, StoredMessage, persist_prepared_ingest
from app.ingest.workflow import (
    StaleTargetError,
    _BatchEntry,
    _promote_orphan_in_state,
    commit_accepted_proposals,
)
from app.judge.lookup import NeighborFact
from app.main import create_app


def _settings() -> Settings:
    return Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
    )


def test_serialize_card_row_attributes_last_quote_to_newest_fact_source() -> None:
    card_id = uuid4()
    fact_src_id = uuid4()
    newer_src_id = uuid4()
    now = datetime(2026, 1, 20, tzinfo=timezone.utc)

    card = _serialize_card_row(
        (
            card_id,
            "api-gateway",
            "edge",
            now,
            "Use session cookies",
            "@maya",
            date(2026, 1, 14),
            fact_src_id,
            "PR #119",
            newer_src_id,
            "Issue #200",
            "@sam",
            date(2026, 1, 20),
            "Unrelated issue body",
        )
    )

    assert card["lastQuote"] == {
        "text": "Use session cookies",
        "author": "@maya",
        "sourceId": str(fact_src_id),
        "sourceLabel": "PR #119",
        "dateLabel": "14 jan",
    }


def test_fetch_card_detail_uses_two_sql_queries() -> None:
    card_id = uuid4()
    src_id = uuid4()
    fact_id = uuid4()
    queries: list[str] = []

    class _Cur:
        def __init__(self) -> None:
            self._idx = 0

        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            queries.append(sql)
            self._idx = len(queries)

        def fetchall(self) -> list[tuple[object, ...]]:
            if self._idx == 1:
                return [
                    (
                        card_id,
                        "card",
                        "sub",
                        datetime(2026, 1, 1, tzinfo=timezone.utc),
                        src_id,
                        card_id,
                        "call_note",
                        "Standup",
                        "@maya",
                        date(2026, 1, 10),
                        None,
                        "Body",
                    )
                ]
            return [
                (
                    fact_id,
                    card_id,
                    src_id,
                    "Use cookies",
                    "auth",
                    "@maya",
                    date(2026, 1, 10),
                    "live",
                    "Body",
                    True,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            ]

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

    detail = fetch_card_detail(_Conn(), card_id)  # type: ignore[arg-type]
    assert detail is not None
    assert len(queries) == 2
    assert detail["card"]["summary"] == "Use cookies"
    assert detail["card"]["lastQuote"]["sourceId"] == str(src_id)


def test_resolve_conflict_returns_409_when_already_resolved() -> None:
    group_id = uuid4()
    winner_id = uuid4()
    card_id = uuid4()

    class _Cur:
        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, _sql: str, _params: object = None) -> None:
            return None

        def fetchall(self) -> list[tuple[object, ...]]:
            return [(winner_id, card_id, date(2026, 1, 10), "live")]

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

        def rollback(self) -> None:
            return None

    app = create_app(settings=_settings(), db_ping=lambda: None)
    app.dependency_overrides[get_db] = lambda: _Conn()
    client = TestClient(app)
    resp = client.post(
        f"/conflicts/{group_id}/resolve",
        json={"winnerFactId": str(winner_id)},
    )
    assert resp.status_code == 409


def test_ingest_rejects_both_github_url_and_raw_text() -> None:
    class _Cur:
        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, _sql: str, _params: object = None) -> None:
            return None

        def fetchone(self) -> tuple[int]:
            return (1,)

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

    app = create_app(settings=_settings(), db_ping=lambda: None)
    app.dependency_overrides[get_db] = lambda: _Conn()
    client = TestClient(app)
    resp = client.post(
        f"/cards/{uuid4()}/ingest",
        json={
            "githubUrl": "https://github.com/acme/repo/issues/1",
            "rawText": "also pasted text",
        },
    )
    assert resp.status_code == 400
    assert "not both" in resp.json()["detail"].lower()


def test_commit_raises_stale_target_error_when_target_is_dead() -> None:
    card_id = uuid4()
    src_id = uuid4()
    msg_id = uuid4()
    target_id = uuid4()

    class _Proposal:
        id = "p-1"
        sourceId = str(src_id)
        sourceMessageId = str(msg_id)
        claim = "Use cookies"
        lane = "auth"
        author = "@maya"
        date = "2026-01-14"
        evidenceQuote = "Use cookies"
        judgment = "kill"
        targetFactId = str(target_id)
        keepBoth = False
        reason = "replace"

    class _Cur:
        def __init__(self) -> None:
            self._last_sql = ""

        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            self._last_sql = sql

        def fetchone(self) -> tuple[object, ...] | None:
            if "to_regclass" in self._last_sql:
                return (False,)
            return None

        def fetchall(self) -> list[tuple[object, ...]]:
            if "FROM source_messages" in self._last_sql:
                return [(src_id, msg_id, "Use cookies")]
            if "LOWER(TRIM(claim))" in self._last_sql:
                return []
            return [(target_id, None, "dead")]

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

        def rollback(self) -> None:
            return None

    with pytest.raises(StaleTargetError):
        commit_accepted_proposals(
            _Conn(),  # type: ignore[arg-type]
            card_id=card_id,
            proposals=[_Proposal()],
            settings=_settings(),
            precomputed_embeddings=[[0.1, 0.2]],
        )


def test_promote_orphan_in_state_respects_members_outside_top_k() -> None:
    group_id = "grp-1"
    overlay_entry = _BatchEntry(
        id="overlay-1",
        claim="C",
        lane="auth",
        author="@a",
        date=date(2026, 1, 10),
        status="conflict",
        evidence_quote="C",
        conflict_group_id=group_id,
        embedding=[1.0, 0.0],
    )
    killed_neighbor = NeighborFact(
        id="db-1",
        claim="A",
        lane="auth",
        author="@a",
        date=date(2026, 1, 1),
        status="conflict",
        evidence_quote="A",
        conflict_group_id=group_id,
        similarity=0.9,
    )
    # DB actually has 2 members in grp-1 (db-1 killed + db-2 outside top_k) + 1 overlay survivor = 2 left!
    _promote_orphan_in_state(
        [overlay_entry],
        [killed_neighbor],
        group_id,
        killed_db_ids={"db-1"},
        promoted_db_ids=set(),
        db_group_member_counts={group_id: 2},
    )
    assert overlay_entry.status == "conflict"
    assert overlay_entry.conflict_group_id == group_id


def test_persist_prepared_ingest_acquires_advisory_lock_for_github_url() -> None:
    executed: list[str] = []
    src_id = uuid4()
    msg_id = uuid4()

    class _Cur:
        def __init__(self) -> None:
            self._sql = ""

        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            executed.append(sql)
            self._sql = sql

        def fetchone(self) -> tuple[object]:
            if "to_regclass" in self._sql:
                return (False,)
            if "INSERT INTO sources" in self._sql:
                return (src_id,)
            return (msg_id,)

        def fetchall(self) -> list[tuple[object, ...]]:
            return [(msg_id, "issue:1")]

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

    prepared = PreparedIngest(
        source_id=str(uuid4()),
        reused_source=False,
        kind="github_issue",
        title="Issue #1",
        author="@maya",
        source_date=date(2026, 1, 10),
        url="https://github.com/acme/repo/issues/1",
        body="Body",
        new_messages=[
            StoredMessage(
                id=str(uuid4()),
                source_id="tmp",
                external_message_id="issue:1",
                author="@maya",
                posted_at=datetime(2026, 1, 10, tzinfo=timezone.utc),
                body="Body",
            )
        ],
        skipped_count=0,
    )
    persist_prepared_ingest(_Conn(), card_id=str(uuid4()), prepared=prepared)  # type: ignore[arg-type]
    assert any("pg_advisory_xact_lock" in sql for sql in executed)
