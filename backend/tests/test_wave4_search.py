from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db, get_http_client
from app.api.search import router as search_router
from app.config import Settings
from app.db import connect
from app.judge.embeddings import format_vector
from app.main import create_app

LOCAL_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    env_path = LOCAL_ENV_PATH
    if not env_path.exists():
        fallback = os.getenv("DOTENV_PATH", "").strip()
        if fallback:
            env_path = Path(fallback)
    if env_path.exists():
        load_dotenv(env_path, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _basis_vec(index: int, dim: int = 1536) -> list[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def _make_app(
    *,
    db_override: object,
    http_client: httpx.Client | None = None,
) -> TestClient:
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_model="gemini-embedding-001",
        embedding_dim=1536,
    )
    app = create_app(settings=settings, db_ping=lambda: None)
    app.include_router(search_router)
    app.dependency_overrides[get_db] = db_override  # type: ignore[assignment]
    if http_client is not None:
        app.dependency_overrides[get_http_client] = lambda: http_client
    return TestClient(app)


def _insert_card(cur: psycopg.Cursor, name: str) -> str:
    cur.execute(
        "INSERT INTO cards (name, subtitle) VALUES (%s, 'search test') RETURNING id",
        (name,),
    )
    return str(cur.fetchone()[0])


def _insert_source(
    cur: psycopg.Cursor,
    *,
    card_id: str,
    kind: str,
    title: str,
    author: str,
    source_date: date,
    url: str | None,
    body: str,
) -> str:
    cur.execute(
        """
        INSERT INTO sources (card_id, kind, title, author, date, url, body)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (card_id, kind, title, author, source_date, url, body),
    )
    return str(cur.fetchone()[0])


def _insert_message(
    cur: psycopg.Cursor,
    *,
    source_id: str,
    external_message_id: str,
    author: str,
    posted_at: datetime,
    body: str,
) -> str:
    cur.execute(
        """
        INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id
        """,
        (source_id, external_message_id, author, posted_at, body),
    )
    return str(cur.fetchone()[0])


def _insert_fact(
    cur: psycopg.Cursor,
    *,
    card_id: str,
    source_id: str,
    source_message_id: str,
    claim: str,
    lane: str,
    author: str,
    fact_date: date,
    status: str = "live",
    evidence_quote: str,
    evidence_start: int | None = 0,
    evidence_end: int | None = None,
    evidence_verified: bool = True,
    killed_by_fact_id: str | None = None,
    killed_reason: str | None = None,
    killed_on_date: date | None = None,
    conflict_group_id: str | None = None,
    embedding: list[float] | None = None,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
) -> str:
    if evidence_verified and evidence_start is not None and evidence_end is None:
        evidence_end = evidence_start + len(evidence_quote)
    emb_literal = format_vector(embedding) if embedding is not None else None
    cur.execute(
        """
        INSERT INTO facts (
            card_id, source_id, source_message_id, claim, lane, author, date,
            status, evidence_quote, evidence_start, evidence_end, evidence_verified,
            killed_by_fact_id, killed_reason, killed_on_date, conflict_group_id,
            embedding, embedding_model, embedding_dim
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s::vector, %s, %s
        )
        RETURNING id
        """,
        (
            card_id,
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
            killed_by_fact_id,
            killed_reason,
            killed_on_date,
            conflict_group_id,
            emb_literal,
            embedding_model,
            embedding_dim,
        ),
    )
    return str(cur.fetchone()[0])


def test_empty_query_makes_zero_db_or_embed_calls() -> None:
    def _fail_db() -> Iterator[psycopg.Connection]:
        raise AssertionError("DB must not be called for empty query")

    def _fail_http(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Embedding API must not be called for empty query")

    mock_http = httpx.Client(transport=httpx.MockTransport(_fail_http))
    try:
        client = _make_app(db_override=_fail_db, http_client=mock_http)

        r1 = client.get("/search")
        assert r1.status_code == 200
        assert r1.json() == {"query": "", "semantic": False, "results": []}

        r2 = client.get("/search?q=%20%20%09&semantic=true")
        assert r2.status_code == 200
        assert r2.json() == {"query": "", "semantic": True, "results": []}
    finally:
        mock_http.close()


def test_invalid_filters_return_400_without_db_or_embed_calls() -> None:
    def _fail_db() -> Iterator[psycopg.Connection]:
        raise AssertionError("DB must not be called for invalid filters")

    def _fail_http(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Embedding API must not be called for invalid filters")

    mock_http = httpx.Client(transport=httpx.MockTransport(_fail_http))
    try:
        client = _make_app(db_override=_fail_db, http_client=mock_http)

        assert client.get("/search?q=redis&card_id=not-a-uuid").status_code == 400
        assert client.get("/search?q=redis&status=archived").status_code == 400
        assert client.get("/search?q=redis&limit=0").status_code == 422
        assert client.get("/search?q=redis&limit=101").status_code == 422
    finally:
        mock_http.close()


def test_search_uses_real_neon_schema_without_mocks() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        try:
            def _fail_http(_request: httpx.Request) -> httpx.Response:
                raise AssertionError("Embedding API must not be called for empty or keyword search")

            def _yield_conn() -> Iterator[psycopg.Connection]:
                yield conn

            mock_http = httpx.Client(transport=httpx.MockTransport(_fail_http))
            try:
                client = _make_app(db_override=_yield_conn, http_client=mock_http)
                resp = client.get(f"/search?q=no_such_token_{uuid4().hex}")
                assert resp.status_code == 200
                assert resp.json()["results"] == []
            finally:
                mock_http.close()
        finally:
            conn.rollback()


def test_keyword_search_cross_card_filters_and_message_url() -> None:
    url = _get_database_url()
    token = f"kwtok{uuid4().hex[:8]}"

    def _fail_http(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Keyword search must not call embedding API")

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http = httpx.Client(transport=httpx.MockTransport(_fail_http))
        try:
            with conn.cursor() as cur:
                card_a_name = f"Auth-{token}"
                card_b_name = f"Billing-{token}"
                card_a = _insert_card(cur, card_a_name)
                card_b = _insert_card(cur, card_b_name)

                src_a_url = "https://github.com/acme/recall/pull/77"
                src_a = _insert_source(
                    cur,
                    card_id=card_a,
                    kind="github_pr",
                    title="PR #77",
                    author="@maya",
                    source_date=date(2026, 2, 10),
                    url=src_a_url,
                    body=f"Switch auth to {token} sessions.",
                )
                msg_a = _insert_message(
                    cur,
                    source_id=src_a,
                    external_message_id="comment:987654",
                    author="@maya",
                    posted_at=datetime(2026, 2, 10, 14, 30, tzinfo=timezone.utc),
                    body=f"Switch auth to {token} sessions.",
                )
                src_b = _insert_source(
                    cur,
                    card_id=card_b,
                    kind="github_issue",
                    title="Issue #12",
                    author="@sam",
                    source_date=date(2026, 2, 12),
                    url="https://github.com/acme/recall/issues/12",
                    body=f"Billing cache note mentions {token}.",
                )
                msg_b_review = _insert_message(
                    cur,
                    source_id=src_b,
                    external_message_id="review_comment:555",
                    author="@sam",
                    posted_at=datetime(2026, 2, 12, 9, 0, tzinfo=timezone.utc),
                    body=f"Billing cache note mentions {token}.",
                )

                fact_live = _insert_fact(
                    cur,
                    card_id=card_a,
                    source_id=src_a,
                    source_message_id=msg_a,
                    claim=f"Use {token} for sessions",
                    lane="auth",
                    author="@maya",
                    fact_date=date(2026, 2, 10),
                    status="live",
                    evidence_quote=f"Switch auth to {token} sessions.",
                )
                fact_dead = _insert_fact(
                    cur,
                    card_id=card_a,
                    source_id=src_a,
                    source_message_id=msg_a,
                    claim=f"Drop old {token} cookie format",
                    lane="auth",
                    author="@maya",
                    fact_date=date(2026, 2, 8),
                    status="dead",
                    evidence_quote=f"Switch auth to {token} sessions.",
                    killed_by_fact_id=fact_live,
                    killed_reason="superseded by new format",
                    killed_on_date=date(2026, 2, 10),
                )
                group_id = str(uuid4())
                fact_conflict = _insert_fact(
                    cur,
                    card_id=card_b,
                    source_id=src_b,
                    source_message_id=msg_b_review,
                    claim=f"Keep {token} invoices cached",
                    lane="billing",
                    author="@sam",
                    fact_date=date(2026, 2, 12),
                    status="conflict",
                    evidence_quote=f"Billing cache note mentions {token}.",
                    conflict_group_id=group_id,
                )

            def _override_db() -> Iterator[psycopg.Connection]:
                yield conn

            client = _make_app(db_override=_override_db, http_client=mock_http)

            # Cross-card search returns all 3 matches across both cards.
            resp = client.get(f"/search?q={token}")
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["query"] == token
            assert payload["semantic"] is False
            by_id = {item["id"]: item for item in payload["results"]}
            assert set(by_id.keys()) == {fact_live, fact_dead, fact_conflict}

            live_item = by_id[fact_live]
            assert live_item["cardId"] == card_a
            assert live_item["cardName"] == card_a_name
            assert live_item["sourceId"] == src_a
            assert live_item["sourceTitle"] == "PR #77"
            assert live_item["sourceUrl"] == src_a_url
            assert live_item["date"] == "2026-02-10"
            assert live_item["dateLabel"] == "10 feb"
            assert live_item["status"] == "live"
            assert live_item["evidenceVerified"] is True
            assert live_item["evidenceStart"] == 0
            assert live_item["evidenceEnd"] == len(live_item["evidenceQuote"])
            assert live_item["messageBody"] == f"Switch auth to {token} sessions."
            assert live_item["messageAuthor"] == "@maya"
            assert live_item["messageDate"] == "2026-02-10"
            assert live_item["messageDateLabel"] == "10 feb"
            assert live_item["messageUrl"] == f"{src_a_url}#issuecomment-987654"
            assert isinstance(live_item["score"], float)
            assert "killedReason" not in live_item
            assert "conflictGroupId" not in live_item

            dead_item = by_id[fact_dead]
            assert dead_item["killedByFactId"] == fact_live
            assert dead_item["killedReason"] == "superseded by new format"
            assert dead_item["killedOnDate"] == "2026-02-10"

            conflict_item = by_id[fact_conflict]
            assert conflict_item["conflictGroupId"] == group_id
            assert (
                conflict_item["messageUrl"]
                == "https://github.com/acme/recall/issues/12#discussion_r555"
            )

            # card_id filter
            r_card = client.get(f"/search?q={token}&card_id={card_b}").json()
            assert [item["id"] for item in r_card["results"]] == [fact_conflict]

            # lane filter (case-insensitive + trimmed)
            r_lane = client.get(f"/search?q={token}&lane=%20AUTH%20").json()
            assert {item["id"] for item in r_lane["results"]} == {fact_live, fact_dead}

            # status filter (case-insensitive + trimmed)
            r_status = client.get(f"/search?q={token}&status=%20DEAD%20").json()
            assert [item["id"] for item in r_status["results"]] == [fact_dead]

            # Empty optional filters are treated as None
            r_empty_filters = client.get(f"/search?q={token}&card_id=%20&lane=&status=").json()
            assert len(r_empty_filters["results"]) == 3

            # limit filter
            r_limit = client.get(f"/search?q={token}&limit=1").json()
            assert len(r_limit["results"]) == 1
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_semantic_hybrid_rrf_embeds_once_and_strictly_filters_model_dim() -> None:
    url = _get_database_url()
    token = f"semtok{uuid4().hex[:8]}"
    query_vec = _basis_vec(1535)
    near_vec = [0.0] * 1536
    near_vec[1535] = 0.8
    near_vec[1534] = 0.6
    ortho_vec = _basis_vec(1534)

    embed_calls = 0

    def _embed_handler(request: httpx.Request) -> httpx.Response:
        nonlocal embed_calls
        embed_calls += 1
        assert "generativelanguage.googleapis.com" in str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        assert len(body["requests"]) == 1
        assert body["requests"][0]["outputDimensionality"] == 1536
        return httpx.Response(200, json={"embeddings": [{"values": query_vec}]})

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http = httpx.Client(transport=httpx.MockTransport(_embed_handler))
        try:
            with conn.cursor() as cur:
                card_id = _insert_card(cur, f"Semantic-{token}")
                src_id = _insert_source(
                    cur,
                    card_id=card_id,
                    kind="call_note",
                    title="Architecture sync",
                    author="@maya",
                    source_date=date(2026, 2, 15),
                    url=None,
                    body=f"Notes on {token} caching.",
                )
                msg_id = _insert_message(
                    cur,
                    source_id=src_id,
                    external_message_id="raw",
                    author="@maya",
                    posted_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                    body=f"Notes on {token} caching.",
                )

                # Matches both vector and keyword -> should rank first via RRF.
                fact_both = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Adopt {token} caching",
                    lane="infra",
                    author="@maya",
                    fact_date=date(2026, 2, 15),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=near_vec,
                    embedding_model="gemini-embedding-001",
                    embedding_dim=1536,
                )
                # Vector match only (no keyword token).
                fact_vec_only = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim="Keep sessions warm in memory",
                    lane="infra",
                    author="@sam",
                    fact_date=date(2026, 2, 14),
                    evidence_quote="Notes on warm memory.",
                    embedding=query_vec,
                    embedding_model="gemini-embedding-001",
                    embedding_dim=1536,
                )
                # Keyword match only (orthogonal vector).
                fact_fts_only = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Measure {token} latency",
                    lane="infra",
                    author="@lee",
                    fact_date=date(2026, 2, 13),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=ortho_vec,
                    embedding_model="gemini-embedding-001",
                    embedding_dim=1536,
                )

                # Must be strictly excluded (ADR 0006): wrong model.
                fact_wrong_model = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Wrong model {token}",
                    lane="infra",
                    author="@maya",
                    fact_date=date(2026, 2, 16),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=query_vec,
                    embedding_model="other-embedding-model",
                    embedding_dim=1536,
                )
                # Must be strictly excluded: wrong dim.
                fact_wrong_dim = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Wrong dim {token}",
                    lane="infra",
                    author="@maya",
                    fact_date=date(2026, 2, 16),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=query_vec,
                    embedding_model="gemini-embedding-001",
                    embedding_dim=768,
                )
                # Must be strictly excluded: NULL model and dim.
                fact_null_meta = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Null meta {token}",
                    lane="infra",
                    author="@maya",
                    fact_date=date(2026, 2, 16),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=query_vec,
                    embedding_model=None,
                    embedding_dim=None,
                )
                # Must be strictly excluded: NULL embedding.
                fact_null_emb = _insert_fact(
                    cur,
                    card_id=card_id,
                    source_id=src_id,
                    source_message_id=msg_id,
                    claim=f"Null emb {token}",
                    lane="infra",
                    author="@maya",
                    fact_date=date(2026, 2, 16),
                    evidence_quote=f"Notes on {token} caching.",
                    embedding=None,
                    embedding_model="gemini-embedding-001",
                    embedding_dim=1536,
                )

            def _override_db() -> Iterator[psycopg.Connection]:
                yield conn

            client = _make_app(db_override=_override_db, http_client=mock_http)
            resp = client.get(f"/search?q={token}&card_id={card_id}&semantic=true")
            assert resp.status_code == 200
            assert embed_calls == 1

            payload = resp.json()
            assert payload["query"] == token
            assert payload["semantic"] is True
            ids = [item["id"] for item in payload["results"]]
            assert set(ids) == {fact_both, fact_vec_only, fact_fts_only}
            assert fact_wrong_model not in ids
            assert fact_wrong_dim not in ids
            assert fact_null_meta not in ids
            assert fact_null_emb not in ids
            # fact_both appears in both vector and FTS legs, so its RRF score beats single-leg hits.
            assert ids[0] == fact_both
            assert payload["results"][0]["score"] > payload["results"][1]["score"]
            # No GitHub source_url -> messageUrl omitted; sourceUrl stays None.
            assert payload["results"][0]["sourceUrl"] is None
            assert "messageUrl" not in payload["results"][0]
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_semantic_embed_errors_map_cleanly() -> None:
    url = _get_database_url()
    with connect(url) as conn:
        try:
            for upstream_code, expected_code in ((429, 429), (503, 503)):
                def _status_handler(
                    _request: httpx.Request, code: int = upstream_code
                ) -> httpx.Response:
                    return httpx.Response(code, json={"error": "upstream"})

                mock_http = httpx.Client(transport=httpx.MockTransport(_status_handler))
                try:
                    def _yield_conn() -> Iterator[psycopg.Connection]:
                        yield conn

                    client = _make_app(db_override=_yield_conn, http_client=mock_http)
                    resp = client.get("/search?q=redis&semantic=true")
                    assert resp.status_code == expected_code
                finally:
                    mock_http.close()

            def _network_error(_request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("unreachable")

            mock_http = httpx.Client(transport=httpx.MockTransport(_network_error))
            try:
                def _yield_conn_net() -> Iterator[psycopg.Connection]:
                    yield conn

                client = _make_app(db_override=_yield_conn_net, http_client=mock_http)
                resp = client.get("/search?q=redis&semantic=true")
                assert resp.status_code == 502
            finally:
                mock_http.close()
        finally:
            conn.rollback()
