from __future__ import annotations

from typing import Any

import httpx

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


def groq_chat_json(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_url: str = GROQ_CHAT_URL,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> tuple[str, dict[str, Any]]:
    """Send a JSON-mode chat completion request to Groq and return (content, usage)."""
    request_body = {
        "model": model.strip(),
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }

    def _run(http_client: httpx.Client) -> tuple[str, dict[str, Any]]:
        response = http_client.post(api_url, headers=headers, json=request_body)
        response.raise_for_status()
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Unexpected Groq response shape") from exc
        usage = data.get("usage")
        return content, usage if isinstance(usage, dict) else {}

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=timeout) as managed_client:
        return _run(managed_client)
