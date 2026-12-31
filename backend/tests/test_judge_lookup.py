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
from app.judge import (
    DEFAULT_SIMILARITY_THRESHOLD as REEXPORTED_DEFAULT_SIMILARITY_THRESHOLD,
    derive_message_kind as reexported_derive_message_kind,
    embed_texts as reexported_embed_texts,
)
from app.judge.embeddings import embed_text, embed_texts, format_vector
from app.judge.lookup import (
    DEFAULT_SIMILARITY_THRESHOLD,
    NeighborFact,
    derive_message_kind,
    find_candidate_facts,
)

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
    seen_url = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_url
        seen_url = str(request.url)
        seen_body.update(json.loads(request.content.decode("utf-8")))
        assert request.headers.get("x-goog-api-key") == "test-key"
        return httpx.Response(200, json={"embeddings": [{"values": [0.1, 0.2, 0.3, 0.4]}]})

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
    assert seen_url == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"
    )
    requests = seen_body["requests"]
    assert isinstance(requests, list) and len(requests) == 1
    assert requests[0]["outputDimensionality"] == 4
    assert requests[0]["model"] == "models/gemini-embedding-001"
    assert requests[0]["content"] == {"parts": [{"text": "Use session cookies for auth"}]}
    assert "taskType" not in requests[0]


def test_embed_text_handles_zero_norm_vector_safely() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [{"values": [0.0, 0.0, 0.0, 0.0]}]})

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
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}]})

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

    assert "taskType" not in bodies[0]["requests"][0]  # type: ignore[index]
    assert "taskType" not in bodies[1]["requests"][0]  # type: ignore[index]
    assert bodies[2]["requests"][0]["taskType"] == "SEMANTIC_SIMILARITY"  # type: ignore[index]


def test_embed_text_retries_429_503_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.http_retry.time.sleep", sleeps.append)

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
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vec = embed_text("retry me", api_key="test-key", output_dimensionality=2, client=client)

    assert calls == 4
    assert sleeps == [1.5, 1.0, 2.0]
    assert vec == pytest.approx([0.6, 0.8])


def test_embed_text_raises_after_bounded_429_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.http_retry.time.sleep", sleeps.append)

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
    monkeypatch.setattr("app.http_retry.time.sleep", sleeps.append)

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
        return httpx.Response(200, json={"embeddings": [{"values": [0.1, 0.2]}]})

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

    with pytest.raises(RuntimeError, match="EMBEDDING_MODEL"):
        embed_text("hello", api_key="test-key", model="  ")

    with pytest.raises(ValueError, match="output_dimensionality must be positive"):
        embed_text("hello", api_key="test-key", output_dimensionality=0)

    with pytest.raises(ValueError, match="Cannot embed empty text"):
        embed_text("   ", api_key="test-key")


def test_embed_texts_batch_shape_order_and_reexport() -> None:
    assert reexported_embed_texts is embed_texts
    assert embed_texts([], api_key="test-key") == []

    seen_requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append((str(request.url), body))
        assert request.headers.get("x-goog-api-key") == "test-key"
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": [3.0, 4.0]},
                    {"values": [0.0, 5.0]},
                    {"values": [6.0, 8.0]},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vectors = embed_texts(
            [" first ", "second", "third"],
            api_key="test-key",
            model="gemini-embedding-001",
            output_dimensionality=2,
            task_type="RETRIEVAL_DOCUMENT",
            client=client,
        )

    assert len(seen_requests) == 1
    url, body = seen_requests[0]
    assert url == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"
    )
    assert body == {
        "requests": [
            {
                "model": "models/gemini-embedding-001",
                "content": {"parts": [{"text": "first"}]},
                "outputDimensionality": 2,
                "taskType": "RETRIEVAL_DOCUMENT",
            },
            {
                "model": "models/gemini-embedding-001",
                "content": {"parts": [{"text": "second"}]},
                "outputDimensionality": 2,
                "taskType": "RETRIEVAL_DOCUMENT",
            },
            {
                "model": "models/gemini-embedding-001",
                "content": {"parts": [{"text": "third"}]},
                "outputDimensionality": 2,
                "taskType": "RETRIEVAL_DOCUMENT",
            },
        ]
    }
    assert vectors[0] == pytest.approx([0.6, 0.8])
    assert vectors[1] == pytest.approx([0.0, 1.0])
    assert vectors[2] == pytest.approx([0.6, 0.8])


def test_embed_texts_chunks_over_100_and_preserves_order() -> None:
    chunk_sizes: list[int] = []
    seen_texts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        reqs = body["requests"]
        chunk_sizes.append(len(reqs))
        embeddings = []
        for req in reqs:
            text = req["content"]["parts"][0]["text"]
            seen_texts.append(text)
            idx = int(text.split("-")[1])
            embeddings.append({"values": [float(idx + 1), 1.0]})
        return httpx.Response(200, json={"embeddings": embeddings})

    texts = [f"item-{i}" for i in range(205)]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ordered = embed_texts(texts, api_key="test-key", output_dimensionality=2, client=client)

    assert chunk_sizes == [100, 100, 5]
    assert seen_texts == texts
    assert len(ordered) == 205
    for idx, vec in enumerate(ordered):
        norm = math.sqrt((idx + 1) ** 2 + 1.0)
        assert vec == pytest.approx([(idx + 1) / norm, 1.0 / norm])


def test_embed_texts_validation_and_bad_response_shapes() -> None:
    with pytest.raises(ValueError, match="Cannot embed empty text"):
        embed_texts(["ok", "   "], api_key="test-key", output_dimensionality=2)

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        embed_texts(["ok"], api_key="", output_dimensionality=2)

    with pytest.raises(RuntimeError, match="EMBEDDING_MODEL"):
        embed_texts(["ok"], api_key="test-key", model=" ", output_dimensionality=2)

    with pytest.raises(ValueError, match="output_dimensionality must be positive"):
        embed_texts(["ok"], api_key="test-key", output_dimensionality=-1)

    def count_mismatch(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [{"values": [1.0, 0.0]}]})

    with httpx.Client(transport=httpx.MockTransport(count_mismatch)) as client:
        with pytest.raises(ValueError, match="Expected 2 embeddings in batch response, got 1"):
            embed_texts(["a", "b"], api_key="test-key", output_dimensionality=2, client=client)

    def bad_embeddings_type(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": {"values": [1.0, 0.0]}})

    with httpx.Client(transport=httpx.MockTransport(bad_embeddings_type)) as client:
        with pytest.raises(ValueError, match="Unexpected Gemini embedding response shape"):
            embed_texts(["a"], api_key="test-key", output_dimensionality=2, client=client)

    def missing_values(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [{}]})

    with httpx.Client(transport=httpx.MockTransport(missing_values)) as client:
        with pytest.raises(ValueError, match="Unexpected Gemini embedding response shape"):
            embed_texts(["a"], api_key="test-key", output_dimensionality=2, client=client)

    def non_list_values(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [{"values": "nope"}]})

    with httpx.Client(transport=httpx.MockTransport(non_list_values)) as client:
        with pytest.raises(ValueError, match="Unexpected Gemini embedding values type"):
            embed_texts(["a"], api_key="test-key", output_dimensionality=2, client=client)

    def non_numeric_values(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [{"values": [1.0, "bad"]}]})

    with httpx.Client(transport=httpx.MockTransport(non_numeric_values)) as client:
        with pytest.raises(ValueError, match="Gemini embedding contains non-numeric value"):
            embed_texts(["a"], api_key="test-key", output_dimensionality=2, client=client)


def test_embed_texts_retries_429_and_timeout_per_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.http_retry.time.sleep", sleeps.append)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1.0"})
        if calls == 2:
            raise httpx.ReadTimeout("timeout")
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [3.0, 4.0]} for _ in body["requests"]]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vectors = embed_texts(["a", "b"], api_key="test-key", output_dimensionality=2, client=client)

    assert calls == 3
    assert sleeps == [1.0, 1.0]
    assert vectors == [pytest.approx([0.6, 0.8]), pytest.approx([0.6, 0.8])]


def test_find_candidate_facts_orders_by_cosine_distance_for_hnsw() -> None:
    captured: dict[str, object] = {}

    class _FakeCursor:
        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            if "pg_extension" in sql or sql.startswith("SET LOCAL "):
                return
            captured["sql"] = sql
            captured["params"] = params

        def fetchone(self) -> tuple[object, ...] | None:
            return ("0.8.0",)

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    find_candidate_facts(_FakeConn(), card_id="card-1", embedding=[1.0, 0.0], top_k=5, min_similarity=0.35)  # type: ignore[arg-type]

    sql = str(captured["sql"])
    assert "WITH q AS (SELECT %s::vector AS emb)" in sql
    assert "LEFT JOIN source_messages sm ON sm.id = f.source_message_id" in sql
    assert "sm.external_message_id" in sql
    assert "ORDER BY (f.embedding <=> q.emb) ASC" in sql
    assert "ORDER BY similarity DESC" not in sql
    assert len(captured["params"]) == 4  # type: ignore[arg-type]


def test_default_similarity_threshold_is_065() -> None:
    assert DEFAULT_SIMILARITY_THRESHOLD == 0.65
    assert REEXPORTED_DEFAULT_SIMILARITY_THRESHOLD == 0.65


@pytest.mark.parametrize(
    ("external_message_id", "expected"),
    [
        ("issue:42", "issue"),
        ("comment:99", "comment"),
        ("review:101", "review"),
        ("review_comment:202", "review_comment"),
        ("raw", "raw"),
        ("other:7", "raw"),
        ("", "raw"),
        (None, "raw"),
    ],
)
def test_derive_message_kind(external_message_id: str | None, expected: str) -> None:
    assert reexported_derive_message_kind is derive_message_kind
    assert derive_message_kind(external_message_id) == expected


def test_find_candidate_facts_populates_message_kind_from_left_join() -> None:
    rows = [
        ("f-1", "Use cookies", "auth", "@maya", date(2026, 1, 10), "live", "switch to cookies", None, 0.9, "review_comment:55"),
        ("f-2", "Keep JWTs", "auth", "@sam", date(2026, 1, 9), "live", "keep JWTs", None, 0.7, None),
    ]

    class _FakeCursor:
        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            if "pg_extension" in sql or sql.startswith("SET LOCAL "):
                return
            self.sql = sql
            self.params = params

        def fetchone(self) -> tuple[object, ...] | None:
            return ("0.8.0",)

        def fetchone(self) -> tuple[object, ...] | None:
            return ("0.8.0",)

        def fetchall(self) -> list[tuple[object, ...]]:
            return rows

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    results = find_candidate_facts(_FakeConn(), card_id="card-1", embedding=[1.0, 0.0])  # type: ignore[arg-type]
    assert [r.message_kind for r in results] == ["review_comment", "raw"]

    positional = NeighborFact(
        "f-3", "Claim", "lane", "@dev", date(2026, 1, 8), "live", "quote", None, 0.8
    )
    assert positional.message_kind == "raw"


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
