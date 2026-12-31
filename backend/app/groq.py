from __future__ import annotations

import time
from typing import Any

import httpx

from app.http_retry import (
    RETRYABLE_ERRORS,
    RETRYABLE_STATUS_CODES,
    UpstreamResponseError,
    retry_delay_seconds,
)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_BASE_BACKOFF_SECONDS = 2.0
_MAX_BACKOFF_SECONDS = 30.0


def strip_json_fences(content: str) -> str:
    """Strip leading/trailing markdown code fences (```json ... ``` or ``` ... ```)."""
    text = content.strip()
    if not text.startswith("```"):
        return content
    first_newline = text.find("\n")
    if first_newline == -1:
        return content
    inner = text[first_newline + 1 :]
    if inner.rstrip().endswith("```"):
        inner = inner.rstrip()[:-3].rstrip()
    return inner


def _is_json_schema_rejection(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    text = response.text.lower()
    return any(term in text for term in ("json_schema", "response_format", "structured"))


def accumulate_usage(target: dict[str, int] | None, usage: dict[str, Any]) -> None:
    """Add prompt, completion, and total token counts from an API usage dict into target."""
    if target is None or not usage:
        return
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    prompt_ok = isinstance(prompt, int) and not isinstance(prompt, bool)
    completion_ok = isinstance(completion, int) and not isinstance(completion, bool)
    total_ok = isinstance(total, int) and not isinstance(total, bool)
    if prompt_ok:
        target["prompt_tokens"] = target.get("prompt_tokens", 0) + prompt
    if completion_ok:
        target["completion_tokens"] = target.get("completion_tokens", 0) + completion
    if total_ok:
        target["total_tokens"] = target.get("total_tokens", 0) + total
    elif prompt_ok and completion_ok:
        target["total_tokens"] = target.get("total_tokens", 0) + prompt + completion


def groq_chat_json(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_url: str = GROQ_CHAT_URL,
    timeout: float = 60.0,
    max_retries: int = 3,
    temperature: float = 0,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "response",
    client: httpx.Client | None = None,
) -> tuple[str, dict[str, Any]]:
    """Send a JSON-mode chat completion request to an OpenAI-compatible endpoint."""
    if json_schema is not None:
        response_format: dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": json_schema,
            },
        }
    else:
        response_format = {"type": "json_object"}

    request_body: dict[str, Any] = {
        "model": model.strip(),
        "temperature": temperature,
        "response_format": response_format,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if max_tokens is not None:
        request_body["max_tokens"] = max_tokens
    if reasoning_effort is not None and reasoning_effort.strip():
        request_body["reasoning_effort"] = reasoning_effort.strip()
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }

    def _run(http_client: httpx.Client) -> tuple[str, dict[str, Any]]:
        body = request_body
        attempt = 0
        using_json_schema = json_schema is not None
        fell_back = False

        while True:
            try:
                response = http_client.post(api_url, headers=headers, json=body)
            except RETRYABLE_ERRORS:
                if attempt < max_retries:
                    time.sleep(
                        retry_delay_seconds(
                            None,
                            attempt,
                            base_seconds=_BASE_BACKOFF_SECONDS,
                            max_seconds=_MAX_BACKOFF_SECONDS,
                        )
                    )
                    attempt += 1
                    continue
                raise

            if using_json_schema and not fell_back and _is_json_schema_rejection(response):
                body = {**body, "response_format": {"type": "json_object"}}
                using_json_schema = False
                fell_back = True
                continue

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                time.sleep(
                    retry_delay_seconds(
                        response,
                        attempt,
                        base_seconds=_BASE_BACKOFF_SECONDS,
                        max_seconds=_MAX_BACKOFF_SECONDS,
                    )
                )
                attempt += 1
                continue

            response.raise_for_status()
            data = response.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise UpstreamResponseError("Unexpected chat API response shape") from exc
            if isinstance(content, str) and (not using_json_schema or content.lstrip().startswith("```")):
                content = strip_json_fences(content)
            usage = data.get("usage")
            return content, usage if isinstance(usage, dict) else {}

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=timeout) as managed_client:
        return _run(managed_client)
