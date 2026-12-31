from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.config import Settings

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READ_METHODS = frozenset({"GET", "HEAD"})
_DEFAULT_WINDOW_SECONDS = 60.0
_MAX_TRACKED_KEYS = 4096


class ProposalTokenError(ValueError):
    """Base error for proposal token failures."""


class ProposalTokenMissingError(ProposalTokenError):
    """Raised when a signed proposal token is required but missing."""


class ProposalTokenInvalidError(ProposalTokenError):
    """Raised when a signed proposal token is invalid, tampered, or expired."""


def extract_api_key(request: Request) -> str | None:
    """Extract a shared API key from Authorization: Bearer or X-API-Key."""
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    x_api_key = request.headers.get("x-api-key", "").strip()
    return x_api_key or None


def is_authorized(request: Request, settings: Settings) -> bool:
    """Return True if the request satisfies the optional shared RECALL_API_KEY check."""
    if request.method == "OPTIONS" or request.url.path == "/health":
        return True
    expected = settings.recall_api_key
    if not expected:
        return True
    if request.method in _READ_METHODS and not settings.auth_required_for_reads:
        return True
    provided = extract_api_key(request)
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def classify_rate_bucket(request: Request) -> str | None:
    """Classify a request into ingest, write, read, or None (exempt)."""
    if request.method == "OPTIONS" or request.url.path == "/health":
        return None
    path = request.url.path.rstrip("/")
    if request.method == "POST" and (path.endswith("/ingest") or path.endswith("/ingest/stream")):
        return "ingest"
    if request.method in _MUTATING_METHODS:
        return "write"
    if request.method in _READ_METHODS:
        return "read"
    return None


def rate_limit_for_bucket(bucket: str, settings: Settings) -> int:
    if bucket == "ingest":
        return settings.rate_limit_ingest_per_min
    if bucket == "write":
        return settings.rate_limit_write_per_min
    return settings.rate_limit_read_per_min


def caller_key(request: Request) -> str:
    """Build a non-sensitive rate-limit key from the hashed API key or client IP."""
    provided = extract_api_key(request)
    if provided:
        digest = hashlib.sha256(provided.encode("utf-8")).hexdigest()[:16]
        return f"key:{digest}"
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        first_ip = forwarded.split(",", 1)[0].strip()
        if first_ip:
            return f"ip:{first_ip}"
    if request.client and request.client.host:
        return f"ip:{request.client.host}"
    return "ip:unknown"


class SlidingWindowRateLimiter:
    """Single-instance thread-safe sliding-window rate limiter."""

    def __init__(
        self,
        *,
        window_seconds: float = _DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def allow(self, bucket: str, key: str, limit: int) -> tuple[bool, int]:
        """Record a hit if under limit; otherwise return (False, retry_after_seconds)."""
        now = self._clock()
        cutoff = now - self._window_seconds
        slot = (bucket, key)
        with self._lock:
            if len(self._buckets) > _MAX_TRACKED_KEYS:
                stale_keys = [
                    k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff
                ]
                for stale_key in stale_keys:
                    del self._buckets[stale_key]

            dq = self._buckets.get(slot)
            if dq is None:
                dq = deque()
                self._buckets[slot] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, math.ceil(self._window_seconds - (now - dq[0])))
                return False, retry_after
            dq.append(now)
            return True, 0


def build_unauthorized_response() -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": "Unauthorized"})


def build_rate_limited_response(retry_after: int) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests. Try again shortly."},
        headers={"Retry-After": str(retry_after)},
    )


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def build_proposal_token_claims(
    *,
    card_id: str,
    source_id: str,
    source_message_id: str,
    judgment: str,
    target_fact_id: str | None,
    fact_date: str,
    author: str,
) -> dict[str, Any]:
    """Return the canonical immutable fields bound by proposalToken."""
    return {
        "cardId": card_id,
        "sourceId": source_id,
        "sourceMessageId": source_message_id,
        "judgment": judgment,
        "targetFactId": target_fact_id,
        "date": fact_date,
        "author": author,
    }


def sign_proposal_token(
    claims: dict[str, Any],
    *,
    secret: str,
    ttl_seconds: int = 3600,
    now: float | None = None,
) -> str:
    """Sign immutable proposal fields with HMAC-SHA256 and an expiration timestamp."""
    current = int(time.time() if now is None else now)
    payload = {**claims, "exp": current + ttl_seconds}
    encoded_payload = _b64url_encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    )
    signature = hmac.new(
        secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64url_encode(signature)}"


def verify_proposal_token(
    token: str | None,
    *,
    expected_claims: dict[str, Any],
    secret: str,
    now: float | None = None,
) -> None:
    """Verify HMAC signature, expiry, and immutable bound fields for a proposal token."""
    if not token or not token.strip():
        raise ProposalTokenMissingError("Missing proposalToken")

    parts = token.strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ProposalTokenInvalidError("Invalid proposalToken")

    encoded_payload, encoded_sig = parts
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    try:
        actual_sig = _b64url_decode(encoded_sig)
    except Exception as exc:
        raise ProposalTokenInvalidError("Invalid proposalToken") from exc
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise ProposalTokenInvalidError("Invalid proposalToken signature")

    try:
        payload = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
    except Exception as exc:
        raise ProposalTokenInvalidError("Invalid proposalToken payload") from exc
    if not isinstance(payload, dict):
        raise ProposalTokenInvalidError("Invalid proposalToken payload")

    exp = payload.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise ProposalTokenInvalidError("Invalid proposalToken expiry")
    current = int(time.time() if now is None else now)
    if exp <= current:
        raise ProposalTokenInvalidError("proposalToken expired")

    for field_name, expected_value in expected_claims.items():
        if payload.get(field_name) != expected_value:
            raise ProposalTokenInvalidError(
                f"proposalToken mismatch for {field_name}"
            )
