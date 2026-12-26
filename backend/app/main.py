from __future__ import annotations

from collections.abc import Callable

import psycopg
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import cards_router, ingest_router
from app.config import Settings, load_settings


def _ping_database(database_url: str) -> None:
    with psycopg.connect(database_url, prepare_threshold=None, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()


def create_app(
    settings: Settings | None = None,
    db_ping: Callable[[], None] | None = None,
) -> FastAPI:
    resolved = settings if settings is not None else load_settings()
    ping = db_ping if db_ping is not None else (lambda: _ping_database(resolved.database_url))

    app = FastAPI(title="Recall Backend", version="0.1.0")
    app.state.settings = resolved
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(cards_router)
    app.include_router(ingest_router)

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
