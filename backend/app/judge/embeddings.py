from __future__ import annotations

import math
import time

import httpx

from app.http_retry import RETRYABLE_ERRORS, RETRYABLE_STATUS_CODES, retry_delay_seconds

GEMINI_BATCH_EMBED_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
_MAX_BATCH_SIZE = 100
_MAX_RETRIES = 3
_BASE_BACKOFF_SECONDS = 0.5
_MAX_BACKOFF_SECONDS = 8.0


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def format_vector(embedding: list[float]) -> str:
    """Format a float vector as a pgvector text literal."""
    return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"


def _normalize_vector(values: list[float]) -> list[float]:
    """L2-normalize a vector; return as-is if its norm is zero."""
    norm = math.sqrt(sum(v * v for v in values))
    if norm == 0.0:
        return values
    return [v / norm for v in values]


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
        except RETRYABLE_ERRORS:
            if attempt >= _MAX_RETRIES:
                raise
            time.sleep(
                retry_delay_seconds(
                    None,
                    attempt,
                    base_seconds=_BASE_BACKOFF_SECONDS,
                    max_seconds=_MAX_BACKOFF_SECONDS,
                )
            )
            continue
        if response.status_code in RETRYABLE_STATUS_CODES and attempt < _MAX_RETRIES:
            time.sleep(
                retry_delay_seconds(
                    response,
                    attempt,
                    base_seconds=_BASE_BACKOFF_SECONDS,
                    max_seconds=_MAX_BACKOFF_SECONDS,
                )
            )
            continue
        response.raise_for_status()
        return response
    raise RuntimeError("Unreachable retry loop exit")  # pragma: no cover


def _validate_and_normalize_embedding(
    item: object,
    output_dimensionality: int,
) -> list[float]:
    if not isinstance(item, dict) or "values" not in item:
        raise ValueError("Unexpected Gemini embedding response shape")
    raw_values = item["values"]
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


def embed_texts(
    texts: list[str],
    *,
    api_key: str,
    model: str = "gemini-embedding-001",
    output_dimensionality: int = 1536,
    task_type: str | None = None,
    client: httpx.Client | None = None,
) -> list[list[float]]:
    """Embed texts using Google Gemini batchEmbedContents API, validate lengths, and L2-normalize."""
    if not texts:
        return []
    if not api_key or not api_key.strip():
        raise RuntimeError("Missing required environment variable: GEMINI_API_KEY")
    if not model or not model.strip():
        raise RuntimeError("Missing required environment variable: EMBEDDING_MODEL")
    if output_dimensionality <= 0:
        raise ValueError("output_dimensionality must be positive")

    cleaned_texts: list[str] = []
    for text in texts:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Cannot embed empty text")
        cleaned_texts.append(cleaned)

    model_name = model.strip()
    url = GEMINI_BATCH_EMBED_URL.format(model=model_name)
    cleaned_task_type = task_type.strip() if task_type is not None and task_type.strip() else None
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }

    def _run(http_client: httpx.Client) -> list[list[float]]:
        results: list[list[float]] = []
        for start in range(0, len(cleaned_texts), _MAX_BATCH_SIZE):
            chunk = cleaned_texts[start : start + _MAX_BATCH_SIZE]
            requests: list[dict[str, object]] = []
            for cleaned in chunk:
                item: dict[str, object] = {
                    "model": f"models/{model_name}",
                    "content": {"parts": [{"text": cleaned}]},
                    "outputDimensionality": output_dimensionality,
                }
                if cleaned_task_type is not None:
                    item["taskType"] = cleaned_task_type
                requests.append(item)

            response = _post_with_retry(
                http_client,
                url,
                headers=headers,
                json_body={"requests": requests},
            )
            data = response.json()
            if not isinstance(data, dict) or "embeddings" not in data:
                raise ValueError("Unexpected Gemini embedding response shape")
            raw_embeddings = data["embeddings"]
            if not isinstance(raw_embeddings, list):
                raise ValueError("Unexpected Gemini embedding response shape")
            if len(raw_embeddings) != len(chunk):
                raise ValueError(
                    f"Expected {len(chunk)} embeddings in batch response, got {len(raw_embeddings)}"
                )
            for raw_item in raw_embeddings:
                results.append(
                    _validate_and_normalize_embedding(raw_item, output_dimensionality)
                )
        return results

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as managed_client:
        return _run(managed_client)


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
    return embed_texts(
        [text],
        api_key=api_key,
        model=model,
        output_dimensionality=output_dimensionality,
        task_type=task_type,
        client=client,
    )[0]
