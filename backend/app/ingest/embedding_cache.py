from __future__ import annotations

import threading
import time
from collections import OrderedDict

import httpx

from app.config import Settings
from app.judge import embed_text

EmbeddingCacheKey = tuple[str, str, int]


class EmbeddingCache:
    """Thread-safe bounded TTL/LRU cache keyed by (normalized_claim, model, dim)."""

    def __init__(self, *, max_size: int = 1024, ttl_seconds: float = 3600.0) -> None:
        self._max_size = max_size
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._items: OrderedDict[EmbeddingCacheKey, tuple[float, list[float]]] = OrderedDict()

    def get(self, key: EmbeddingCacheKey) -> list[float] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires_at, vec = entry
            if expires_at <= now:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return list(vec)

    def set(self, key: EmbeddingCacheKey, vec: list[float]) -> None:
        expires_at = time.monotonic() + self._ttl_seconds
        copied = list(vec)
        with self._lock:
            self._items[key] = (expires_at, copied)
            self._items.move_to_end(key)
            while len(self._items) > self._max_size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


embedding_cache = EmbeddingCache()


def cache_key(claim: str, settings: Settings) -> EmbeddingCacheKey:
    normalized = " ".join(claim.strip().lower().split())
    return (normalized, settings.embedding_model, settings.embedding_dim)


def get_or_embed_claim(
    *,
    claim: str,
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> list[float]:
    """Return a cached embedding for (normalized_claim, model, dim) or compute and cache it."""
    key = cache_key(claim, settings)
    cached = embedding_cache.get(key)
    if cached is not None:
        return cached
    vec = embed_text(
        claim,
        api_key=settings.gemini_api_key,
        model=settings.embedding_model,
        output_dimensionality=settings.embedding_dim,
        client=http_client,
    )
    embedding_cache.set(key, vec)
    return vec
