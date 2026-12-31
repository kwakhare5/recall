from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

import httpx
import psycopg

from app.config import Settings
from app.judge import embed_text, format_vector

EmbeddingCacheKey = tuple[str, str, int]


def text_hash(normalized_claim: str) -> str:
    """Return a stable SHA-256 hex digest for a normalized claim string."""
    return hashlib.sha256(normalized_claim.encode("utf-8")).hexdigest()


def load_embedding_from_db(
    conn: psycopg.Connection,
    key: EmbeddingCacheKey,
) -> list[float] | None:
    """Read a cached vector from Postgres embedding_cache (requires migration 0003)."""
    normalized, model, dim = key
    digest = text_hash(normalized)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT embedding::text
            FROM embedding_cache
            WHERE text_hash = %s AND model = %s AND dim = %s
            """,
            (digest, model, dim),
        )
        row = cur.fetchone()
    if row is None or not row[0]:
        return None
    raw = str(row[0]).strip().strip("[]")
    if not raw:
        return None
    return [float(part) for part in raw.split(",")]


def save_embedding_to_db(
    conn: psycopg.Connection,
    key: EmbeddingCacheKey,
    vec: list[float],
) -> None:
    """Upsert a computed vector into Postgres embedding_cache (requires migration 0003)."""
    normalized, model, dim = key
    digest = text_hash(normalized)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO embedding_cache (text_hash, model, dim, embedding, updated_at)
            VALUES (%s, %s, %s, %s::vector, now())
            ON CONFLICT (text_hash, model, dim)
            DO UPDATE SET embedding = EXCLUDED.embedding, updated_at = now()
            """,
            (digest, model, dim, format_vector(vec)),
        )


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
