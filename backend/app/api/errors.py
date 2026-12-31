from __future__ import annotations

import httpx
from fastapi import HTTPException


def upstream_http_error(exc: Exception, *, service: str) -> HTTPException:
    """Map upstream HTTP/network errors to clean plain-English FastAPI HTTPExceptions."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return HTTPException(
                status_code=429,
                detail=f"{service} rate limit reached. Try again shortly.",
            )
        if code == 404 and service == "GitHub":
            return HTTPException(
                status_code=404,
                detail="GitHub issue or PR not found.",
            )
        if code in (401, 403) and service == "GitHub":
            return HTTPException(
                status_code=502,
                detail="GitHub rejected the request (check token or rate limit).",
            )
        if code in (500, 502, 503, 504):
            return HTTPException(
                status_code=503,
                detail=f"{service} is temporarily unavailable. Try again shortly.",
            )
        return HTTPException(
            status_code=502,
            detail=f"{service} returned HTTP {code}.",
        )
    if isinstance(exc, httpx.TimeoutException):
        return HTTPException(
            status_code=503,
            detail=f"{service} timed out. Try again shortly.",
        )
    if isinstance(exc, httpx.RequestError):
        return HTTPException(
            status_code=502,
            detail=f"Could not reach {service}. Try again shortly.",
        )
    return HTTPException(
        status_code=502,
        detail=f"{service} returned an unexpected response.",
    )
