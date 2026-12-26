from __future__ import annotations

import httpx

GEMINI_EMBED_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"


def format_vector(embedding: list[float]) -> str:
    """Format a float vector as a pgvector text literal."""
    return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"


def embed_text(
    text: str,
    *,
    api_key: str,
    model: str = "gemini-embedding-001",
    output_dimensionality: int = 1536,
    client: httpx.Client | None = None,
) -> list[float]:
    """Embed text using Google Gemini embeddings API and validate exact vector length."""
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
    request_body = {
        "model": f"models/{model.strip()}",
        "content": {"parts": [{"text": cleaned}]},
        "outputDimensionality": output_dimensionality,
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }

    def _run(http_client: httpx.Client) -> list[float]:
        response = http_client.post(url, headers=headers, json=request_body)
        response.raise_for_status()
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
            return [float(value) for value in raw_values]
        except (TypeError, ValueError) as exc:
            raise ValueError("Gemini embedding contains non-numeric value") from exc

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as managed_client:
        return _run(managed_client)
