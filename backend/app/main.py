from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api import cards_router, facts_router, ingest_router, search_router
from app.config import Settings, load_settings
from app.db import create_pool
from app.observability import register_observability_middleware
from app.security import (
    SlidingWindowRateLimiter,
    build_rate_limited_response,
    build_unauthorized_response,
    caller_key,
    classify_rate_bucket,
    is_authorized,
    rate_limit_for_bucket,
)


def _ping_database(pool: ConnectionPool) -> None:
    with pool.connection(timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool: ConnectionPool | None = getattr(app.state, "db_pool", None)
    if pool is not None:
        pool.open(wait=False)
    http_client: httpx.Client | None = getattr(app.state, "http_client", None)
    if http_client is None or http_client.is_closed:
        http_client = httpx.Client(timeout=60.0)
        app.state.http_client = http_client
    try:
        yield
    finally:
        if pool is not None:
            pool.close()
        http_client.close()


def create_app(
    settings: Settings | None = None,
    db_ping: Callable[[], None] | None = None,
) -> FastAPI:
    resolved = settings if settings is not None else load_settings()
    if db_ping is None:
        pool: ConnectionPool | None = create_pool(resolved.database_url)
        ping = lambda: _ping_database(pool)  # noqa: E731
    else:
        pool = None
        ping = db_ping

    app = FastAPI(title="Recall Backend", version="0.1.0", lifespan=_lifespan)
    app.state.settings = resolved
    app.state.db_pool = pool
    app.state.http_client = None
    app.state.rate_limiter = SlidingWindowRateLimiter()

    @app.middleware("http")
    async def security_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if not is_authorized(request, resolved):
            return build_unauthorized_response()
        bucket = classify_rate_bucket(request)
        if bucket is not None:
            limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
            allowed, retry_after = limiter.allow(
                bucket,
                caller_key(request, resolved),
                rate_limit_for_bucket(bucket, resolved),
            )
            if not allowed:
                return build_rate_limited_response(retry_after)
        return await call_next(request)

    register_observability_middleware(app)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(cards_router)
    app.include_router(facts_router)
    app.include_router(ingest_router)
    app.include_router(search_router)

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            ping()
        except Exception:
            return JSONResponse(status_code=503, content={"status": "error", "db": "unreachable"})
        return JSONResponse(status_code=200, content={"status": "ok", "db": "ok"})

    return app


def get_app() -> FastAPI:
    return create_app()
