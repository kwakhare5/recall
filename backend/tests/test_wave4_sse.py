from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db, get_http_client
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.security import build_proposal_token_claims, verify_proposal_token


def _get_database_url() -> str:
    env_file = os.getenv("DOTENV_PATH", "").strip()
    env_path = Path(env_file) if env_file else Path(__file__).resolve().parent.parent / ".env"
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


def _make_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgres://unused",
        "groq_api_key": "groq-test",
        "gemini_api_key": "gemini-test",
        "extraction_model": "extract-model",
        "judgment_model": "judge-model",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _parse_sse_events(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    normalized = raw_body.replace("\r\n", "\n")
    for frame in normalized.split("\n\n"):
        if not frame.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in frame.split("\n"):
            if not line or line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "event":
                event_name = value
            elif field == "data":
                data_lines.append(value)
        assert data_lines, f"SSE frame missing data: {frame!r}"
        events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def _make_ai_handler(
    *,
    claim: str,
    evidence_quote: str,
    empty: bool = False,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        body = json.loads(request.content.decode("utf-8"))
        user_payload = json.loads(body["messages"][1]["content"])
        msg = user_payload["messages"][0]
        facts = (
            []
            if empty
            else [
                {
                    "source_message_id": msg["source_message_id"],
                    "claim": claim,
                    "lane": "cache",
                    "author": "@maya",
                    "date": "2026-01-12",
                    "evidence_quote": evidence_quote,
                }
            ]
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"facts": facts})}}]},
        )

    return httpx.MockTransport(handler)


def _create_test_app(
    conn: psycopg.Connection,
    transport: httpx.MockTransport,
    **setting_overrides: object,
) -> tuple[TestClient, httpx.Client]:
    settings = _make_settings(
        rate_limit_ingest_per_min=50,
        rate_limit_write_per_min=50,
        **setting_overrides,
    )
    app = create_app(settings=settings, db_ping=lambda: None)
    mock_http = httpx.Client(transport=transport)

    def _override_db() -> Iterator[psycopg.Connection]:
        yield conn

    def _override_http() -> httpx.Client:
        return mock_http

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_http_client] = _override_http
    return TestClient(app), mock_http


def test_ingest_and_stream_match_payload_and_emit_stages_in_order() -> None:
    url = _get_database_url()
    secret = "sse-signing-secret"
    claim = f"Use Redis cache {uuid4().hex[:6]}"
    quote = "We will cache API responses in Redis."
    note_text = f"{quote} TTL is five minutes."

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http: httpx.Client | None = None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'sse test') RETURNING id",
                    (f"sse-{uuid4().hex[:8]}",),
                )
                card_id = str(cur.fetchone()[0])

            client, mock_http = _create_test_app(
                conn,
                _make_ai_handler(claim=claim, evidence_quote=quote),
                proposal_signing_secret=secret,
                proposal_token_ttl_seconds=3600,
            )

            # Pre-stream validation errors remain standard HTTP JSON errors.
            assert (
                client.post(
                    "/cards/not-a-uuid/ingest/stream",
                    json={"rawText": note_text},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/cards/{card_id}/ingest/stream",
                    json={
                        "githubUrl": "https://github.com/org/repo/issues/1",
                        "rawText": note_text,
                    },
                ).status_code
                == 400
            )

            payload = {
                "rawText": note_text,
                "title": "cache note",
                "author": "@maya",
                "date": "2026-01-12",
            }
            plain_resp = client.post(f"/cards/{card_id}/ingest", json=payload)
            assert plain_resp.status_code == 200
            plain_body = plain_resp.json()
            assert len(plain_body["proposals"]) == 1
            assert plain_body["proposals"][0].get("proposalToken")

            with client.stream(
                "POST",
                f"/cards/{card_id}/ingest/stream",
                json=payload,
                headers={"Accept": "text/event-stream"},
            ) as stream_resp:
                assert stream_resp.status_code == 200
                assert stream_resp.headers["content-type"].startswith("text/event-stream")
                assert stream_resp.headers.get("cache-control") == "no-cache"
                assert stream_resp.headers.get("x-accel-buffering") == "no"
                raw_sse = stream_resp.read().decode("utf-8")

            events = _parse_sse_events(raw_sse)
            non_timing_events = [(n, d) for n, d in events if n != "timing"]
            timing_events = [d for n, d in events if n == "timing"]
            assert [name for name, _ in non_timing_events] == [
                "fetching",
                "extracting",
                "embedding",
                "judging",
                "done",
            ]
            assert len(timing_events) == 1
            assert timing_events[0]["totalMs"] >= 0
            assert timing_events[0]["llmMs"] >= 0
            for stage_name, stage_data in non_timing_events[:-1]:
                assert stage_data["stage"] == stage_name
                assert isinstance(stage_data["message"], str) and stage_data["message"].strip()

            done_body = non_timing_events[-1][1]
            assert set(done_body.keys()) == set(plain_body.keys())
            assert done_body["reusedSource"] == plain_body["reusedSource"]
            assert done_body["notModified"] == plain_body["notModified"]
            assert done_body["skippedCount"] == plain_body["skippedCount"]
            assert done_body["editedCount"] == plain_body["editedCount"]
            assert len(done_body["proposals"]) == 1

            plain_prop = plain_body["proposals"][0]
            done_prop = done_body["proposals"][0]
            assert set(done_prop.keys()) == set(plain_prop.keys())
            assert done_prop["claim"] == plain_prop["claim"]
            assert done_prop["evidenceQuote"] == plain_prop["evidenceQuote"]
            assert done_prop["judgment"] == plain_prop["judgment"]
            assert done_prop.get("proposalToken")

            verify_proposal_token(
                done_prop["proposalToken"],
                expected_claims=build_proposal_token_claims(
                    card_id=card_id,
                    source_id=done_prop["sourceId"],
                    source_message_id=done_prop["sourceMessageId"],
                    judgment=done_prop["judgment"],
                    target_fact_id=done_prop.get("targetFactId"),
                    fact_date=done_prop["date"],
                    author=done_prop["author"],
                ),
                secret=secret,
            )
        finally:
            if mock_http is not None:
                mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


@pytest.mark.parametrize(
    ("upstream_status", "expected_status", "expected_snippet"),
    [
        (429, 429, "rate limit"),
        (500, 503, "temporarily unavailable"),
    ],
)
def test_stream_emits_error_event_on_upstream_ai_failure(
    upstream_status: int,
    expected_status: int,
    expected_snippet: str,
) -> None:
    url = _get_database_url()

    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            upstream_status,
            headers={"Retry-After": "0"},
            json={"error": {"message": "secret-internal-detail"}},
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http: httpx.Client | None = None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'sse error') RETURNING id",
                    (f"sse-err-{uuid4().hex[:8]}",),
                )
                card_id = str(cur.fetchone()[0])

            client, mock_http = _create_test_app(
                conn,
                httpx.MockTransport(failing_handler),
            )
            with client.stream(
                "POST",
                f"/cards/{card_id}/ingest/stream",
                json={"rawText": "Use Redis for caching.", "date": "2026-01-12"},
            ) as stream_resp:
                assert stream_resp.status_code == 200
                raw_sse = stream_resp.read().decode("utf-8")

            events = _parse_sse_events(raw_sse)
            assert events[-1][0] == "error"
            error_payload = events[-1][1]
            assert error_payload["status"] == expected_status
            assert expected_snippet in error_payload["detail"].lower()
            assert "traceback" not in error_payload["detail"].lower()
            assert "secret-internal-detail" not in error_payload["detail"]
            assert all(name != "done" for name, _ in events)
        finally:
            if mock_http is not None:
                mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_stream_finishes_with_done_for_empty_and_not_modified() -> None:
    url = _get_database_url()
    github_url = f"https://github.com/acme/recall-test/issues/{int(uuid4().int % 100000) + 1}"

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(request.url):
            assert request.headers.get("If-None-Match") == '"etag-sse-1"'
            return httpx.Response(304)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"facts": []})}}]},
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        mock_http: httpx.Client | None = None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'sse empty') RETURNING id",
                    (f"sse-empty-{uuid4().hex[:8]}",),
                )
                card_id = str(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body, external_etag)
                    VALUES (%s, 'github_issue', 'existing issue', '@maya', '2026-01-10', %s, 'body', %s)
                    RETURNING id
                    """,
                    (card_id, github_url, '"etag-sse-1"'),
                )
                source_id = str(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    VALUES (%s, 'issue_body', '@maya', '2026-01-10T00:00:00Z', 'body')
                    """,
                    (source_id,),
                )

            client, mock_http = _create_test_app(conn, httpx.MockTransport(handler))

            # GitHub 304 Not Modified -> fetching -> done (proposals: [])
            with client.stream(
                "POST",
                f"/cards/{card_id}/ingest/stream",
                json={"githubUrl": github_url},
            ) as not_mod_resp:
                assert not_mod_resp.status_code == 200
                not_mod_events = _parse_sse_events(not_mod_resp.read().decode("utf-8"))

            assert [name for name, _ in not_mod_events if name != "timing"] == ["fetching", "done"]
            not_mod_done = not_mod_events[-1][1]
            assert not_mod_done["sourceId"] == source_id
            assert not_mod_done["reusedSource"] is True
            assert not_mod_done["notModified"] is True
            assert not_mod_done["proposals"] == []

            # Empty extraction -> fetching -> extracting -> done (proposals: [])
            with client.stream(
                "POST",
                f"/cards/{card_id}/ingest/stream",
                json={"rawText": "Nothing decided here.", "date": "2026-01-12"},
            ) as empty_resp:
                assert empty_resp.status_code == 200
                empty_events = _parse_sse_events(empty_resp.read().decode("utf-8"))

            assert [name for name, _ in empty_events if name != "timing"] == ["fetching", "extracting", "done"]
            assert empty_events[-1][1]["proposals"] == []
        finally:
            if mock_http is not None:
                mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
