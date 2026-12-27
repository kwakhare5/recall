from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.mcp_server import RecallAPIError, create_mcp_server


def _call_tool(server: Any, name: str, arguments: dict[str, Any] | None = None) -> Any:
    result = asyncio.run(server.call_tool(name, arguments or {}))
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        if "result" in structured and len(structured) == 1:
            return structured["result"]
        return structured
    return result


def test_mcp_exposes_only_readonly_tools() -> None:
    server = create_mcp_server(api_url="http://recall.test")
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert names == {"list_cards", "get_live_facts", "get_card"}


def test_mcp_list_cards_get_live_facts_and_get_card() -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/cards":
            return httpx.Response(200, json=[{"id": "c-1", "name": "auth"}])
        if request.url.path == "/cards/c-1/live":
            return httpx.Response(
                200,
                json={
                    "cardId": "c-1",
                    "name": "auth",
                    "lastUpdated": "14 jan",
                    "live": [{"id": "f-1", "claim": "Use cookies"}],
                    "conflicts": [],
                },
            )
        if request.url.path == "/cards/c-1":
            return httpx.Response(
                200,
                json={"card": {"id": "c-1"}, "sources": [], "facts": []},
            )
        return httpx.Response(404, json={"detail": "Card not found"})

    transport = httpx.MockTransport(handler)
    server = create_mcp_server(api_url="http://recall.test/", transport=transport)

    cards = _call_tool(server, "list_cards")
    assert cards == [{"id": "c-1", "name": "auth"}]

    live = _call_tool(
        server,
        "get_live_facts",
        {"card_id": "c-1", "lane": " auth ", "include_dead": True},
    )
    assert live["cardId"] == "c-1"
    assert live["live"][0]["claim"] == "Use cookies"

    detail = _call_tool(server, "get_card", {"card_id": "c-1"})
    assert detail["card"]["id"] == "c-1"

    assert str(seen_requests[0].url) == "http://recall.test/cards"
    assert str(seen_requests[1].url) == "http://recall.test/cards/c-1/live?lane=auth&include_dead=true"
    assert str(seen_requests[2].url) == "http://recall.test/cards/c-1"


def test_mcp_surfaces_http_and_connection_errors() -> None:
    def not_found_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Card not found"})

    server_404 = create_mcp_server(
        api_url="http://recall.test",
        transport=httpx.MockTransport(not_found_handler),
    )
    with pytest.raises(Exception, match="404"):
        _call_tool(server_404, "get_card", {"card_id": "missing"})

    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    server_offline = create_mcp_server(
        api_url="http://recall.test",
        transport=httpx.MockTransport(offline_handler),
    )
    with pytest.raises(Exception, match="Could not reach Recall API"):
        _call_tool(server_offline, "list_cards")
