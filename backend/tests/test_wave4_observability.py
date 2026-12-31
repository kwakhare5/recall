from __future__ import annotations

import json
import logging
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import DEFAULT_MIGRATIONS_DIR, connect, has_v4_schema
from app.observability import (
    DEFAULT_MODEL_PRICING_PER_1M,
    estimate_cost_usd,
    format_server_timing,
    load_model_pricing,
    record_ingest_run,
    record_timing_span,
    register_observability_middleware,
)


def _get_database_url() -> str:
    dotenv_override = os.getenv("DOTENV_PATH", "").strip()
    env_path = Path(dotenv_override) if dotenv_override else Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def test_estimate_cost_usd_and_load_model_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DEFAULT_MODEL_PRICING_PER_1M == {}
    monkeypatch.delenv("MODEL_PRICING_JSON", raising=False)
    assert load_model_pricing() == {}

    # Unknown model or empty model list returns None (never fake $0.00).
    assert estimate_cost_usd([], 1000, 500, pricing={}) is None
    assert estimate_cost_usd(["unknown-model"], 1000, 500, pricing={"known": (1.0, 2.0)}) is None

    # Dict and list pricing forms both parse cleanly.
    parsed = load_model_pricing(
        '{"model-a":{"input":0.59,"output":0.79},"model-b":[1,2],"model-a-alias":[0.59,0.79]}'
    )
    assert parsed == {
        "model-a": (0.59, 0.79),
        "model-b": (1.0, 2.0),
        "model-a-alias": (0.59, 0.79),
    }

    # Exact Decimal rounded to 6 places for single model.
    cost = estimate_cost_usd(["model-a"], 1000, 2000, pricing=parsed)
    assert cost == Decimal("0.002170")

    # Rounding to 6 decimal places.
    cost_rounded = estimate_cost_usd(["model-a"], 3, 1, pricing=parsed)
    assert cost_rounded == Decimal("0.000003")

    # Duplicate identical model names still resolve cleanly.
    assert estimate_cost_usd(["model-a", "model-a", ""], 1000, 2000, pricing=parsed) == Decimal(
        "0.002170"
    )

    # Distinct models with identical rates still resolve cleanly.
    assert estimate_cost_usd(["model-a", "model-a-alias"], 1000, 2000, pricing=parsed) == Decimal(
        "0.002170"
    )

    # Distinct models with different prices return None rather than guessing.
    assert estimate_cost_usd(["model-a", "model-b"], 1000, 2000, pricing=parsed) is None

    # Invalid JSON / bad shapes / negative or boolean rates raise ValueError.
    with pytest.raises(ValueError):
        load_model_pricing("{not-json")
    with pytest.raises(ValueError):
        load_model_pricing('["not-an-object"]')
    with pytest.raises(ValueError):
        load_model_pricing('{"m":{"input":-1,"output":1}}')
    with pytest.raises(ValueError):
        load_model_pricing('{"m":{"input":true,"output":1}}')
    with pytest.raises(ValueError):
        load_model_pricing('{"m":[1]}')


def test_format_server_timing() -> None:
    assert format_server_timing(12.34, {"db": 4.12, "llm": 6.78}) == "app;dur=12.3, db;dur=4.1, llm;dur=6.8"


def test_observability_middleware_headers_and_redacted_json_log(caplog: pytest.LogCaptureFixture) -> None:
    app = FastAPI()
    register_observability_middleware(app)

    @app.post("/items/check")
    def check_item() -> dict[str, bool]:
        record_timing_span("db", 4.1)
        return {"ok": True}

    @app.get("/items/boom")
    def boom() -> None:
        record_timing_span("db", 2.5)
        raise RuntimeError("secret-boom-details")

    client = TestClient(app, raise_server_exceptions=False)

    with caplog.at_level(logging.INFO, logger="recall.request"):
        resp = client.post(
            "/items/check?token=super-secret-query",
            headers={
                "X-Request-ID": "req_123-abc",
                "Authorization": "Bearer secret-api-key",
            },
            json={"secret_body": "do-not-log-this"},
        )

    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "req_123-abc"
    timing = resp.headers["Server-Timing"]
    assert timing.startswith("app;dur=")
    assert "db;dur=4.1" in timing

    records = [r for r in caplog.records if r.name == "recall.request"]
    assert len(records) == 1
    raw_line = records[0].getMessage()
    payload = json.loads(raw_line)
    assert set(payload.keys()) == {"request_id", "method", "path", "status", "duration_ms"}
    assert payload["request_id"] == "req_123-abc"
    assert payload["method"] == "POST"
    assert payload["path"] == "/items/check"
    assert payload["status"] == 200
    assert isinstance(payload["duration_ms"], (int, float))
    assert "super-secret-query" not in raw_line
    assert "secret-api-key" not in raw_line
    assert "do-not-log-this" not in raw_line

    # Unsafe X-Request-ID is replaced, and unhandled errors still get headers + 1 JSON log.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="recall.request"):
        err_resp = client.get(
            "/items/boom?api_key=leak-me",
            headers={"X-Request-ID": "bad id with spaces!"},
        )

    assert err_resp.status_code == 500
    err_request_id = err_resp.headers["X-Request-ID"]
    assert err_request_id != "bad id with spaces!"
    assert len(err_request_id) == 32
    assert err_resp.headers["Server-Timing"].startswith("app;dur=")
    assert "db;dur=2.5" in err_resp.headers["Server-Timing"]

    err_records = [r for r in caplog.records if r.name == "recall.request"]
    assert len(err_records) == 1
    err_line = err_records[0].getMessage()
    err_payload = json.loads(err_line)
    assert err_payload["request_id"] == err_request_id
    assert err_payload["method"] == "GET"
    assert err_payload["path"] == "/items/boom"
    assert err_payload["status"] == 500
    assert "leak-me" not in err_line
    assert "secret-boom-details" not in err_line


def test_migration_0004_rolled_back_idempotency_and_record_ingest_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Apply 0004 twice inside a rolled-back transaction (leaves live Neon untouched)."""
    url = _get_database_url()
    sql_path = DEFAULT_MIGRATIONS_DIR / "0004_ingest_runs.sql"
    assert sql_path.exists()
    sql = sql_path.read_text(encoding="utf-8")

    with connect(url) as conn:
        try:
            with conn.cursor() as cur:
                # Apply twice to verify full idempotency.
                cur.execute(sql)
                cur.execute(sql)

                assert has_v4_schema(conn) is True

                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'ingest_runs'
                    """
                )
                columns = {row[0] for row in cur.fetchall()}
                expected_columns = {
                    "id",
                    "card_id",
                    "source_id",
                    "models",
                    "prompt_tokens",
                    "completion_tokens",
                    "estimated_usd",
                    "duration_ms",
                    "facts_extracted",
                    "facts_verified",
                    "created_at",
                }
                assert columns == expected_columns
                for forbidden in ("prompt", "body", "secret", "api_key", "headers", "token_raw"):
                    assert forbidden not in columns

                cur.execute(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE schemaname = 'public'
                      AND tablename = 'ingest_runs'
                      AND indexname = 'ingest_runs_card_id_created_idx'
                    """
                )
                assert len(cur.fetchall()) == 1

                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'm0004') RETURNING id",
                    (f"m0004-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body)
                    VALUES (%s, 'github_pr', 'PR', '@a', %s, %s, 'body')
                    RETURNING id
                    """,
                    (card_id, date(2026, 1, 1), f"https://github.com/acme/repo/pull/{uuid4().hex[:6]}"),
                )
                source_id = cur.fetchone()[0]

            # Unknown model records NULL estimated_usd.
            monkeypatch.delenv("MODEL_PRICING_JSON", raising=False)
            unknown_run_id = record_ingest_run(
                conn,
                card_id=card_id,
                source_id=source_id,
                models=["unknown-model-v1"],
                prompt_tokens=1500,
                completion_tokens=400,
                duration_ms=250,
                facts_extracted=5,
                facts_verified=4,
            )
            assert unknown_run_id is not None

            # Configured MODEL_PRICING_JSON records accurate Decimal cost.
            monkeypatch.setenv(
                "MODEL_PRICING_JSON",
                '{"llama-3.3-70b-versatile":{"input":0.59,"output":0.79}}',
            )
            priced_run_id = record_ingest_run(
                conn,
                card_id=card_id,
                source_id=source_id,
                models=["llama-3.3-70b-versatile"],
                prompt_tokens=1000,
                completion_tokens=2000,
                duration_ms=310,
                facts_extracted=3,
                facts_verified=3,
            )
            assert priced_run_id is not None

            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id::text, models, prompt_tokens, completion_tokens,
                           estimated_usd, duration_ms, facts_extracted, facts_verified
                    FROM ingest_runs
                    WHERE id IN (%s, %s)
                    """,
                    (unknown_run_id, priced_run_id),
                )
                rows = {row[0]: row for row in cur.fetchall()}

            assert rows[unknown_run_id][1] == ["unknown-model-v1"]
            assert rows[unknown_run_id][2] == 1500
            assert rows[unknown_run_id][3] == 400
            assert rows[unknown_run_id][4] is None
            assert rows[unknown_run_id][5] == 250
            assert rows[unknown_run_id][6] == 5
            assert rows[unknown_run_id][7] == 4

            assert rows[priced_run_id][1] == ["llama-3.3-70b-versatile"]
            assert rows[priced_run_id][4] == Decimal("0.002170")
            assert rows[priced_run_id][5] == 310
            assert rows[priced_run_id][6] == 3
            assert rows[priced_run_id][7] == 3
        finally:
            conn.rollback()


def test_ingest_endpoint_writes_ingest_runs_row_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from collections.abc import Iterator
    from app.api import get_db, get_http_client
    from app.config import Settings
    from app.main import create_app

    url = _get_database_url()
    sql = (DEFAULT_MIGRATIONS_DIR / "0004_ingest_runs.sql").read_text(encoding="utf-8")
    monkeypatch.delenv("MODEL_PRICING_JSON", raising=False)

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            vec = [1.0] + [0.0] * 1535
            return httpx.Response(
                200,
                json={"embeddings": [{"values": vec} for _ in req_body["requests"]]},
            )
        body = json.loads(request.content.decode("utf-8"))
        user_payload = json.loads(body["messages"][1]["content"])
        msg = user_payload["messages"][0]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "facts": [
                                        {
                                            "source_message_id": msg["source_message_id"],
                                            "claim": "Use Postgres for ledger",
                                            "lane": "db",
                                            "author": "@maya",
                                            "date": "2026-01-10",
                                            "evidence_quote": "Use Postgres for ledger.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            },
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'e2e ledger') RETURNING id",
                    (f"ledger-{uuid4().hex[:8]}",),
                )
                card_id = str(cur.fetchone()[0])

            settings = Settings(
                database_url="postgres://unused",
                groq_api_key="groq-test",
                gemini_api_key="gemini-test",
                extraction_model="unknown-extract",
                judgment_model="unknown-judge",
            )
            app = create_app(settings=settings, db_ping=lambda: None)
            mock_http = httpx.Client(transport=httpx.MockTransport(_mock_llm))

            def _override_db() -> Iterator[object]:
                yield conn

            def _override_http() -> httpx.Client:
                return mock_http

            app.dependency_overrides[get_db] = _override_db
            app.dependency_overrides[get_http_client] = _override_http
            client = TestClient(app)

            resp = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "Use Postgres for ledger.",
                    "author": "@maya",
                    "date": "2026-01-10",
                },
            )
            assert resp.status_code == 200
            assert "app;dur=" in resp.headers["server-timing"]
            mock_http.close()

            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT models, prompt_tokens, completion_tokens, estimated_usd,
                           facts_extracted, facts_verified
                    FROM ingest_runs
                    WHERE card_id = %s
                    """,
                    (card_id,),
                )
                rows = cur.fetchall()

            assert len(rows) == 1
            assert rows[0][0] == ["unknown-extract", "unknown-judge"]
            assert rows[0][1] == 120
            assert rows[0][2] == 30
            assert rows[0][3] is None
            assert rows[0][4] == 1
            assert rows[0][5] == 1
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
