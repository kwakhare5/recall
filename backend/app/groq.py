from __future__ import annotations

import time
from typing import Any

import httpx

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_RETRYABLE_STATUS_CODES = {429, 503}


def _retry_delay_seconds(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(0.5, float(retry_after.strip()))
        except ValueError:
            pass
    return float(2 ** (attempt + 1))


def groq_chat_json(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_url: str = GROQ_CHAT_URL,
    timeout: float = 60.0,
    max_retries: int = 3,
    client: httpx.Client | None = None,
) -> tuple[str, dict[str, Any]]:
    """Send a JSON-mode chat completion request to an OpenAI-compatible endpoint."""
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
        for attempt in range(max_retries + 1):
            response = http_client.post(api_url, headers=headers, json=request_body)
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
                time.sleep(_retry_delay_seconds(response, attempt))
                continue
            response.raise_for_status()
            data = response.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError("Unexpected chat API response shape") from exc
            usage = data.get("usage")
            return content, usage if isinstance(usage, dict) else {}
        raise RuntimeError("Exceeded retry limit for chat completion request")

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=timeout) as managed_client:
        return _run(managed_client)
