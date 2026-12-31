from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from app.api import get_db
from app.config import Settings
from app.db import create_pool
from app.ingest import embedding_cache as embedding_cache_mod
from app.ingest import workflow as workflow_mod
from app.ingest.embedding_cache import cache_key, embedding_cache, get_or_embed_claim
from app.main import create_app
from app.mcp_server import create_mcp_server


def _settings() -> Settings:
    return Settings(
        database_url="postgresql://user:pass@127.0.0.1:1/recall",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_model="gemini-embedding-001",
        embedding_dim=4,
    )


def _call_mcp_tool(server: Any, name: str, arguments: dict[str, Any] | None = None) -> Any:
    result = asyncio.run(server.call_tool(name, arguments or {}))
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        if "result" in structured and len(structured) == 1:
            return structured["result"]
        return structured
    return result


def test_embedding_cache_key_is_global_without_card_id(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings()
    embedding_cache.clear()

    key_a = cache_key("  Use   Session Cookies ", settings)
    key_b = cache_key("use session cookies", settings)
    assert key_a == ("use session cookies", "gemini-embedding-001", 4)
    assert key_a == key_b

    # Backward-compat wrapper in workflow.py ignores card_id and returns the same global key.
    assert workflow_mod._cache_key(uuid4(), "Use session cookies", settings) == key_a
    assert workflow_mod._cache_key(uuid4(), "  USE session cookies  ", settings) == key_a

    embed_calls: list[str] = []

    def fake_embed_text(text: str, **_kwargs: Any) -> list[float]:
        embed_calls.append(text)
        return [1.0, 0.0, 0.0, 0.0]

    monkeypatch.setattr(embedding_cache_mod, "embed_text", fake_embed_text)

    first = get_or_embed_claim(claim="Use session cookies", settings=settings)
    second = get_or_embed_claim(claim="  use   session cookies ", settings=settings)
    assert first == second == [1.0, 0.0, 0.0, 0.0]
    assert embed_calls == ["Use session cookies"]
    embedding_cache.clear()


def test_app_lifespan_manages_http_client_and_registers_gzip() -> None:
    app = create_app(settings=_settings(), db_ping=lambda: None)
    assert any(m.cls is GZipMiddleware for m in app.user_middleware)
    assert app.state.http_client is None

    with TestClient(app) as client:
        shared = app.state.http_client
        assert isinstance(shared, httpx.Client)
        assert shared.is_closed is False
        assert client.get("/health").status_code == 200

    assert shared.is_closed is True


def test_create_pool_enables_connection_health_check() -> None:
    pool = create_pool("postgresql://user:pass@127.0.0.1:1/recall")
    try:
        assert pool._check is ConnectionPool.check_connection
    finally:
        pool.close()


def test_card_read_endpoints_support_etag_and_304() -> None:
    card_id = uuid4()
    src_id = uuid4()
    fact_id = uuid4()
    created_at = datetime(2026, 1, 10, tzinfo=timezone.utc)
    fact_date = date(2026, 1, 14)

    class _Cur:
        def __init__(self) -> None:
            self._sql = ""

        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, _params: object = None) -> None:
            self._sql = sql

        def fetchone(self) -> tuple[object, ...] | None:
            if "FROM cards c" in self._sql:
                return (
                    card_id,
                    "auth",
                    "session rules",
                    created_at,
                    "Use session cookies",
                    "@maya",
                    fact_date,
                    src_id,
                    "PR #1",
                    src_id,
                    "PR #1",
                    "@maya",
                    fact_date,
                    "Use session cookies",
                )
            return None

        def fetchall(self) -> list[tuple[object, ...]]:
            if "FROM cards c" in self._sql:
                return [
                    (
                        card_id,
                        "auth",
                        "session rules",
                        created_at,
                        src_id,
                        card_id,
                        "call_note",
                        "PR #1",
                        "@maya",
                        fact_date,
                        None,
                        "Use session cookies",
                    )
                ]
            if "JOIN sources s ON s.id = f.source_id" in self._sql:
                return [
                    (
                        fact_id,
                        "Use session cookies",
                        "auth",
                        "@maya",
                        fact_date,
                        src_id,
                        None,
                        "Use session cookies",
                        True,
                        None,
                        "live",
                        None,
                        None,
                        None,
                        None,
                        None,
                    )
                ]
            return [
                (
                    fact_id,
                    card_id,
                    src_id,
                    "Use session cookies",
                    "auth",
                    "@maya",
                    fact_date,
                    "live",
                    "Use session cookies",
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

    app = create_app(settings=_settings(), db_ping=lambda: None)
    app.dependency_overrides[get_db] = lambda: _Conn()

    with TestClient(app) as client:
        detail_resp = client.get(f"/cards/{card_id}")
        assert detail_resp.status_code == 200
        detail_etag = detail_resp.headers.get("etag")
        assert detail_etag and detail_etag.startswith('"') and detail_etag.endswith('"')
        assert detail_resp.headers.get("cache-control") == "no-cache"

        detail_304 = client.get(f"/cards/{card_id}", headers={"If-None-Match": detail_etag})
        assert detail_304.status_code == 304
        assert detail_304.headers.get("etag") == detail_etag
        assert detail_304.headers.get("cache-control") == "no-cache"
        assert detail_304.content == b""

        live_resp = client.get(f"/cards/{card_id}/live")
        assert live_resp.status_code == 200
        live_etag = live_resp.headers.get("etag")
        assert live_etag and live_etag.startswith('"') and live_etag.endswith('"')
        assert live_resp.headers.get("cache-control") == "no-cache"

        live_304 = client.get(f"/cards/{card_id}/live", headers={"If-None-Match": live_etag})
        assert live_304.status_code == 304
        assert live_304.headers.get("etag") == live_etag
        assert live_304.headers.get("cache-control") == "no-cache"
        assert live_304.content == b""


def test_mcp_server_reuses_single_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    created_clients: list[httpx.Client] = []
    real_client_cls = httpx.Client

    def tracking_client(*args: Any, **kwargs: Any) -> httpx.Client:
        instance = real_client_cls(*args, **kwargs)
        created_clients.append(instance)
        return instance

    monkeypatch.setattr("app.mcp_server.httpx.Client", tracking_client)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cards":
            return httpx.Response(200, json=[{"id": "c-1", "name": "auth"}])
        if request.url.path == "/cards/c-1/live":
            return httpx.Response(200, json={"cardId": "c-1", "live": [], "conflicts": []})
        return httpx.Response(200, json={"card": {"id": "c-1"}, "sources": [], "facts": []})

    server = create_mcp_server(api_url="http://recall.test", transport=httpx.MockTransport(handler))
    try:
        assert _call_mcp_tool(server, "list_cards") == [{"id": "c-1", "name": "auth"}]
        assert _call_mcp_tool(server, "get_live_facts", {"card_id": "c-1"})["cardId"] == "c-1"
        assert _call_mcp_tool(server, "get_card", {"card_id": "c-1"})["card"]["id"] == "c-1"
        assert len(created_clients) == 1
        assert created_clients[0].is_closed is False
    finally:
        for c in created_clients:
            c.close()
