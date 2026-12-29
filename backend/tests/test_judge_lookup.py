from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from dotenv import load_dotenv

from app.config import load_settings
from app.db import connect
from app.judge.embeddings import embed_text, format_vector
from app.judge.lookup import find_candidate_facts

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _basis_vector(dim: int, weights: dict[int, float]) -> list[float]:
    vec = [0.0] * dim
    for idx, value in weights.items():
        vec[idx] = value
    return vec


def test_load_settings_judgment_model_fallback_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://example")
    monkeypatch.setenv("GROQ_API_KEY", "groq-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test")
    monkeypatch.setenv("EXTRACTION_MODEL", "extract-model")
    monkeypatch.delenv("JUDGMENT_MODEL", raising=False)

    settings = load_settings(env_file=None)
    assert settings.judgment_model == "extract-model"

    monkeypatch.setenv("JUDGMENT_MODEL", "judge-model")
    settings_override = load_settings(env_file=None)
    assert settings_override.judgment_model == "judge-model"


def test_embed_text_sends_output_dimensionality_and_validates_length() -> None:
    seen_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content.decode("utf-8")))
        assert request.headers.get("x-goog-api-key") == "test-key"
        return httpx.Response(200, json={"embedding": {"values": [0.1, 0.2, 0.3, 0.4]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vec = embed_text(
            "Use session cookies for auth",
            api_key="test-key",
            model="gemini-embedding-001",
            output_dimensionality=4,
            client=client,
        )

    expected_norm = math.sqrt(0.1**2 + 0.2**2 + 0.3**2 + 0.4**2)
    assert vec == pytest.approx([v / expected_norm for v in [0.1, 0.2, 0.3, 0.4]])
    assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-9)
    assert seen_body["outputDimensionality"] == 4
    assert seen_body["model"] == "models/gemini-embedding-001"
    assert "taskType" not in seen_body


def test_embed_text_handles_zero_norm_vector_safely() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embedding": {"values": [0.0, 0.0, 0.0, 0.0]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vec = embed_text(
            "zero vector",
            api_key="test-key",
            output_dimensionality=4,
            client=client,
        )

    assert vec == [0.0, 0.0, 0.0, 0.0]


def test_embed_text_task_type_inclusion_and_omission() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"embedding": {"values": [3.0, 4.0]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        embed_text("a", api_key="test-key", output_dimensionality=2, client=client)
        embed_text("b", api_key="test-key", output_dimensionality=2, task_type="  ", client=client)
        embed_text(
            "c",
            api_key="test-key",
            output_dimensionality=2,
            task_type="SEMANTIC_SIMILARITY",
            client=client,
        )

    assert "taskType" not in bodies[0]
    assert "taskType" not in bodies[1]
    assert bodies[2]["taskType"] == "SEMANTIC_SIMILARITY"


def test_embed_text_retries_429_503_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.judge.embeddings.time.sleep", sleeps.append)

    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1.5"})
        if calls == 2:
            return httpx.Response(503)
        if calls == 3:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, json={"embedding": {"values": [3.0, 4.0]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vec = embed_text("retry me", api_key="test-key", output_dimensionality=2, client=client)

    assert calls == 4
    assert sleeps == [1.5, 1.0, 2.0]
    assert vec == pytest.approx([0.6, 0.8])


def test_embed_text_raises_after_bounded_429_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.judge.embeddings.time.sleep", sleeps.append)

    calls = 0

    def always_429(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "999"})

    with httpx.Client(transport=httpx.MockTransport(always_429)) as client:
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            embed_text("still limited", api_key="test-key", output_dimensionality=2, client=client)

    assert exc_info.value.response.status_code == 429
    assert calls == 4
    assert sleeps == [8.0, 8.0, 8.0]


def test_embed_text_does_not_retry_non_transient_4xx(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.judge.embeddings.time.sleep", sleeps.append)

    calls = 0

    def bad_request(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400)

    with httpx.Client(transport=httpx.MockTransport(bad_request)) as client:
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            embed_text("bad", api_key="test-key", output_dimensionality=2, client=client)

    assert exc_info.value.response.status_code == 400
    assert calls == 1
    assert sleeps == []


def test_embed_text_rejects_wrong_dimension_and_bad_shape() -> None:
    def wrong_len(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embedding": {"values": [0.1, 0.2]}})

    with httpx.Client(transport=httpx.MockTransport(wrong_len)) as client:
        with pytest.raises(ValueError, match="Expected embedding length 4, got 2"):
            embed_text("hello", api_key="test-key", output_dimensionality=4, client=client)

    def bad_shape(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    with httpx.Client(transport=httpx.MockTransport(bad_shape)) as client:
        with pytest.raises(ValueError, match="Unexpected Gemini embedding response shape"):
            embed_text("hello", api_key="test-key", output_dimensionality=4, client=client)

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        embed_text("hello", api_key="")


def test_find_candidate_facts_orders_by_cosine_distance_for_hnsw() -> None:
    captured: dict[str, object] = {}

    class _FakeCursor:
        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...]) -> None:
            captured["sql"] = sql
            captured["params"] = params

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    find_candidate_facts(_FakeConn(), card_id="card-1", embedding=[1.0, 0.0], top_k=5, min_similarity=0.35)  # type: ignore[arg-type]

    sql = str(captured["sql"])
    assert "ORDER BY (embedding <=> %s::vector) ASC" in sql
    assert "ORDER BY similarity DESC" not in sql
    assert len(captured["params"]) == 6  # type: ignore[arg-type]


def test_find_candidate_facts_scopes_card_status_threshold_and_ignores_lane() -> None:
    url = _get_database_url()
    dim = 1536
    query_vec = _basis_vector(dim, {0: 1.0})
    near_vec = _basis_vector(dim, {0: 0.8, 1: 0.6})  # cosine sim = 0.8
    low_vec = _basis_vector(dim, {0: 0.2, 1: 0.9797959})  # cosine sim = 0.2 < 0.35

    with connect(url) as conn:
        with conn.cursor() as cur:
            tag = uuid4().hex
            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, %s) RETURNING id",
                (f"card-a-{tag}", "lookup test"),
            )
            card_a = str(cur.fetchone()[0])

            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, %s) RETURNING id",
                (f"card-b-{tag}", "other card"),
            )
            card_b = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, 'call_note', 'A', '@maya', %s, NULL, 'note body')
                RETURNING id
                """,
                (card_a, date(2026, 1, 10)),
            )
            src_a = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, 'raw', '@maya', %s, 'note body')
                RETURNING id
                """,
                (src_a, datetime(2026, 1, 10, tzinfo=timezone.utc)),
            )
            msg_a = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, 'call_note', 'B', '@sam', %s, NULL, 'other body')
                RETURNING id
                """,
                (card_b, date(2026, 1, 10)),
            )
            src_b = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, 'raw', '@sam', %s, 'other body')
                RETURNING id
                """,
                (src_b, datetime(2026, 1, 10, tzinfo=timezone.utc)),
            )
            msg_b = str(cur.fetchone()[0])

            def insert_fact(
                card_id: str,
                source_id: str,
                msg_id: str,
                claim: str,
                lane: str,
                status: str,
                vec: list[float] | None,
                conflict_group_id: str | None = None,
            ) -> str:
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id, embedding
                    )
                    VALUES (%s, %s, %s, %s, %s, '@maya', %s, %s, 'note', 0, 4, true, %s, %s::vector)
                    RETURNING id
                    """,
                    (
                        card_id,
                        source_id,
                        msg_id,
                        claim,
                        lane,
                        date(2026, 1, 10),
                        status,
                        conflict_group_id,
                        format_vector(vec) if vec is not None else None,
                    ),
                )
                return str(cur.fetchone()[0])

            gid = str(uuid4())
            id_live_diff_lane = insert_fact(card_a, src_a, msg_a, "Use session cookies", "login", "live", query_vec)
            id_conflict = insert_fact(card_a, src_a, msg_a, "Use JWTs", "auth", "conflict", near_vec, gid)
            insert_fact(card_a, src_a, msg_a, "Old dead claim", "auth", "dead", query_vec)
            insert_fact(card_a, src_a, msg_a, "Unrelated claim", "deploy", "live", low_vec)
            insert_fact(card_a, src_a, msg_a, "No vector yet", "auth", "live", None)
            insert_fact(card_b, src_b, msg_b, "Other card claim", "auth", "live", query_vec)

            results = find_candidate_facts(
                conn,
                card_id=card_a,
                embedding=query_vec,
                top_k=5,
                min_similarity=0.35,
            )
            assert [r.id for r in results] == [id_live_diff_lane, id_conflict]
            assert results[0].lane == "login"
            assert results[0].similarity > results[1].similarity
            assert results[1].conflict_group_id == gid

            limited = find_candidate_facts(
                conn,
                card_id=card_a,
                embedding=query_vec,
                top_k=1,
                min_similarity=0.35,
            )
            assert [r.id for r in limited] == [id_live_diff_lane]

        conn.rollback()
