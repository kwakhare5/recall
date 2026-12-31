from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.http_retry import request_with_retry
from app.ingest.github import fetch_github_thread
from app.judge import cosine_similarity
from app.main import create_app


def _settings(*, github_token: str | None = None) -> Settings:
    return Settings(
        database_url="postgresql://user:pass@localhost:5432/recall",
        groq_api_key="test-groq-key",
        gemini_api_key="test-gemini-key",
        extraction_model="extract-model",
        github_token=github_token,
    )


def test_cosine_similarity_handles_zero_and_matching_vectors() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0


def test_request_with_retry_retries_502_and_connect_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.http_retry.time.sleep", lambda _s: None)
    calls = 0

    def send() -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("transient dns")
        if calls == 2:
            return httpx.Response(502)
        return httpx.Response(200, json={"ok": True})

    response = request_with_retry(send, max_retries=3)
    assert response.status_code == 200
    assert calls == 3


def test_fetch_github_thread_sends_auth_header_on_shared_client_skips_empty_body_and_keeps_diff() -> None:
    auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth_headers.append(request.headers.get("Authorization"))
        path = request.url.path
        if path == "/repos/acme/recall/issues/5":
            return httpx.Response(
                200,
                json={
                    "id": 50,
                    "title": "PR title",
                    "body": "   ",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                },
            )
        if path == "/repos/acme/recall/issues/5/comments":
            return httpx.Response(200, json=[])
        if path == "/repos/acme/recall/pulls/5/reviews":
            return httpx.Response(200, json=[])
        if path == "/repos/acme/recall/pulls/5/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 51,
                        "body": "Use Redis here.",
                        "user": {"login": "dev"},
                        "created_at": "2026-01-11T10:00:00Z",
                        "path": "app/auth.py",
                        "diff_hunk": "@@ -1,2 +1,2 @@\n-jwt\n+redis",
                    }
                ],
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as shared_client:
        thread = fetch_github_thread(
            "https://github.com/acme/recall/pull/5",
            github_token="ghp_secret",
            client=shared_client,
        )

    assert len(auth_headers) == 5
    assert all(header == "Bearer ghp_secret" for header in auth_headers)
    assert [m.external_message_id for m in thread.messages] == ["review_comment:51"]
    assert thread.messages[0].path == "app/auth.py"
    assert "redis" in (thread.messages[0].diff_hunk or "")


def test_ingest_rejects_oversized_raw_text() -> None:
    app = create_app(settings=_settings(), db_ping=lambda: None)
    from app.api.cards import get_db

    class _FakeCursor:
        def __init__(self) -> None:
            self._last_sql = ""

        def __enter__(self) -> "_FakeCursor":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            self._last_sql = sql

        def fetchone(self) -> tuple[object, ...] | None:
            if "to_regclass" in self._last_sql:
                return (False,)
            if "FROM sources" in self._last_sql:
                return None
            return (1,)

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    app.dependency_overrides[get_db] = lambda: _FakeConn()
    client = TestClient(app)
    resp = client.post(
        "/cards/00000000-0000-0000-0000-000000000001/ingest",
        json={"rawText": "x" * 200_001},
    )
    assert resp.status_code == 400
    assert "maximum length" in resp.json()["detail"]


def test_ingest_maps_github_rate_limit_to_429() -> None:
    app = create_app(settings=_settings(), db_ping=lambda: None)
    from app.api.cards import get_db
    from app.api.ingest import get_http_client

    class _FakeCursor:
        def __init__(self) -> None:
            self._last_sql = ""

        def __enter__(self) -> "_FakeCursor":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            self._last_sql = sql

        def fetchone(self) -> tuple[object, ...] | None:
            if "to_regclass" in self._last_sql:
                return (False,)
            if "FROM sources" in self._last_sql:
                return None
            return (1,)

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0"})

    app.dependency_overrides[get_db] = lambda: _FakeConn()
    with httpx.Client(transport=httpx.MockTransport(handler)) as fake_client:
        app.dependency_overrides[get_http_client] = lambda: fake_client
        client = TestClient(app)
        resp = client.post(
            "/cards/00000000-0000-0000-0000-000000000001/ingest",
            json={"githubUrl": "https://github.com/acme/recall/issues/99"},
        )

    assert resp.status_code == 429
    assert "GitHub rate limit" in resp.json()["detail"]
