from __future__ import annotations

import os
import weakref
from typing import Any

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_API_URL = "http://localhost:8000"
DEFAULT_TIMEOUT_SECONDS = 15.0


class RecallAPIError(ToolError):
    """Raised when the Recall HTTP API cannot be reached or returns an error."""


def get_api_base_url(api_url: str | None = None) -> str:
    raw = api_url if api_url is not None else os.getenv("RECALL_API_URL", DEFAULT_API_URL)
    base = raw.strip().rstrip("/")
    return base or DEFAULT_API_URL


def _request_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
    api_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    client: httpx.Client | None = None,
) -> Any:
    base_url = get_api_base_url(api_url)
    url = f"{base_url}{path}"
    try:
        if client is not None:
            response = client.get(url, params=params)
        else:
            with httpx.Client(timeout=DEFAULT_TIMEOUT_SECONDS, transport=transport) as temp_client:
                response = temp_client.get(url, params=params)
    except httpx.RequestError as exc:
        raise RecallAPIError(
            f"Could not reach Recall API at {base_url}. Check that the server is running and RECALL_API_URL is set."
        ) from exc

    if response.status_code >= 400:
        detail = response.text.strip()
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("detail"):
                detail = str(payload["detail"])
        except ValueError:
            pass
        message = f"Recall API returned {response.status_code} for {path}"
        if detail:
            message = f"{message}: {detail}"
        raise RecallAPIError(message)

    return response.json()


def create_mcp_server(
    *,
    api_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    client: httpx.Client | None = None,
) -> MCPServer:
    owns_client = client is None
    shared_client = (
        client
        if client is not None
        else httpx.Client(timeout=DEFAULT_TIMEOUT_SECONDS, transport=transport)
    )

    server = MCPServer(
        name="recall",
        instructions=(
            "Read-only decision memory for Recall cards. "
            "Use list_cards to find a card id, get_live_facts to check what is true now "
            "(and see active conflicts), and get_card for full sources and facts."
        ),
    )
    if owns_client:
        weakref.finalize(server, shared_client.close)

    @server.tool()
    def list_cards() -> list[dict[str, Any]]:
        """List all Recall cards with their latest summary and last updated label."""
        return _request_json("/cards", api_url=api_url, client=shared_client)

    @server.tool()
    def get_live_facts(
        card_id: str,
        lane: str | None = None,
        include_dead: bool = False,
    ) -> dict[str, Any]:
        """Get live facts and active conflicts for a card, with verbatim evidence proof."""
        params: dict[str, Any] = {}
        if lane is not None and lane.strip():
            params["lane"] = lane.strip()
        if include_dead:
            params["include_dead"] = "true"
        return _request_json(
            f"/cards/{card_id}/live",
            params=params or None,
            api_url=api_url,
            client=shared_client,
        )

    @server.tool()
    def get_card(card_id: str) -> dict[str, Any]:
        """Get full details for a single card including all sources and facts."""
        return _request_json(f"/cards/{card_id}", api_url=api_url, client=shared_client)

    return server


def main() -> None:
    with httpx.Client(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
        server = create_mcp_server(client=client)
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
