from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

GEMINI_EMBED_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
_RETRYABLE_STATUS_CODES = frozenset({429, 503})
_MAX_RETRIES = 3
_BASE_BACKOFF_SECONDS = 0.5
_MAX_BACKOFF_SECONDS = 8.0


def format_vector(embedding: list[float]) -> str:
    """Format a float vector as a pgvector text literal."""
    return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"


def _normalize_vector(values: list[float]) -> list[float]:
    """L2-normalize a vector; return as-is if its norm is zero."""
    norm = math.sqrt(sum(v * v for v in values))
    if norm == 0.0:
        return values
    return [v / norm for v in values]


def _retry_delay_seconds(response: httpx.Response | None, attempt: int) -> float:
    if response is not None:
        header = response.headers.get("Retry-After")
        if header is not None:
            raw = header.strip()
            if raw:
                try:
                    return min(max(float(raw), 0.0), _MAX_BACKOFF_SECONDS)
                except ValueError:
                    try:
                        target = parsedate_to_datetime(raw)
                        if target.tzinfo is None:
                            target = target.replace(tzinfo=timezone.utc)
                        delta = (target - datetime.now(timezone.utc)).total_seconds()
                        return min(max(delta, 0.0), _MAX_BACKOFF_SECONDS)
                    except (TypeError, ValueError, OverflowError):
                        pass
    return min(_BASE_BACKOFF_SECONDS * (2**attempt), _MAX_BACKOFF_SECONDS)


def _post_with_retry(
    http_client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, object],
) -> httpx.Response:
    for attempt in range(_MAX_RETRIES + 1):
        try:
            response = http_client.post(url, headers=headers, json=json_body)
        except httpx.TimeoutException:
            if attempt >= _MAX_RETRIES:
                raise
            time.sleep(_retry_delay_seconds(None, attempt))
            continue
        if response.status_code in _RETRYABLE_STATUS_CODES and attempt < _MAX_RETRIES:
            time.sleep(_retry_delay_seconds(response, attempt))
            continue
        response.raise_for_status()
        return response
    raise RuntimeError("Unreachable retry loop exit")  # pragma: no cover


def embed_text(
    text: str,
    *,
    api_key: str,
    model: str = "gemini-embedding-001",
    output_dimensionality: int = 1536,
    task_type: str | None = None,
    client: httpx.Client | None = None,
) -> list[float]:
    """Embed text using Google Gemini embeddings API, validate length, and L2-normalize."""
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_API_KEY")
    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: EMBEDDING_MODEL")
    if output_dimensionality <= 0:
        raise ValueError("output_dimensionality must be positive")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Cannot embed empty text")

    url = GEMINI_EMBED_URL.format(model=model.strip())
    request_body: dict[str, object] = {
        "model": f"models/{model.strip()}",
        "content": {"parts": [{"text": cleaned}]},
        "outputDimensionality": output_dimensionality,
    }
    if task_type is not None and task_type.strip():
        request_body["taskType"] = task_type.strip()
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }

    def _run(http_client: httpx.Client) -> list[float]:
        response = _post_with_retry(http_client, url, headers=headers, json_body=request_body)
        data = response.json()
        try:
            raw_values = data["embedding"]["values"]
        except (KeyError, TypeError) as exc:
            raise ValueError("Unexpected Gemini embedding response shape") from exc

        if not isinstance(raw_values, list):
            raise ValueError("Unexpected Gemini embedding values type")
        if len(raw_values) != output_dimensionality:
            raise ValueError(
                f"Expected embedding length {output_dimensionality}, got {len(raw_values)}"
            )
        try:
            values = [float(value) for value in raw_values]
        except (TypeError, ValueError) as exc:
            raise ValueError("Gemini embedding contains non-numeric value") from exc
        return _normalize_vector(values)

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as managed_client:
        return _run(managed_client)
