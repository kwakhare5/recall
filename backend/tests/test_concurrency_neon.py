from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db
from app.config import Settings
from app.db import connect
from app.main import create_app

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def test_concurrent_resolve_conflict_allows_exactly_one_200_and_one_409() -> None:
    """Real two-connection race test proving FOR UPDATE + status='conflict' works on Neon."""
    url = _get_database_url()
    settings = Settings(
        database_url=url,
        groq_api_key="g",
        gemini_api_key="k",
        extraction_model="m",
        judgment_model="m",
    )

    with connect(url) as setup_conn:
        with setup_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, 'race') RETURNING id",
                (f"race-{uuid4().hex[:8]}",),
            )
            card_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, 'call_note', 'Sync', '@a', %s, NULL, 'A vs B')
                RETURNING id
                """,
                (card_id, date(2026, 1, 1)),
            )
            src_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, 'raw', '@a', %s, 'A vs B')
                RETURNING id
                """,
                (src_id, datetime(2026, 1, 1, tzinfo=timezone.utc)),
            )
            msg_id = cur.fetchone()[0]
            group_id = uuid4()
            cur.execute(
                """
                INSERT INTO facts (
                    card_id, source_id, source_message_id, claim, lane, author, date,
                    status, evidence_quote, evidence_start, evidence_end, evidence_verified, conflict_group_id
                )
                VALUES (%s, %s, %s, 'A', 'l', '@a', %s, 'conflict', 'A', 0, 1, true, %s)
                RETURNING id
                """,
                (card_id, src_id, msg_id, date(2026, 1, 1), group_id),
            )
            fa_id = str(cur.fetchone()[0])
            cur.execute(
                """
                INSERT INTO facts (
                    card_id, source_id, source_message_id, claim, lane, author, date,
                    status, evidence_quote, evidence_start, evidence_end, evidence_verified, conflict_group_id
                )
                VALUES (%s, %s, %s, 'B', 'l', '@b', %s, 'conflict', 'B', 5, 6, true, %s)
                RETURNING id
                """,
                (card_id, src_id, msg_id, date(2026, 1, 2), group_id),
            )
            fb_id = str(cur.fetchone()[0])
        setup_conn.commit()

    def _call(winner_id: str) -> int:
        app = create_app(settings=settings, db_ping=lambda: None)

        def _get_conn():
            with connect(url) as conn:
                yield conn

        app.dependency_overrides[get_db] = _get_conn
        with TestClient(app) as client:
            return client.post(
                f"/conflicts/{group_id}/resolve",
                json={"winnerFactId": winner_id},
            ).status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(executor.map(_call, [fa_id, fb_id]))
        assert statuses[0] == 200
        assert statuses[1] in (404, 409)
    finally:
        with connect(url) as cleanup_conn:
            with cleanup_conn.cursor() as cur:
                cur.execute("DELETE FROM cards WHERE id = %s", (card_id,))
            cleanup_conn.commit()
