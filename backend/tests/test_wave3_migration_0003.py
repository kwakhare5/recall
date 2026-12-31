from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import load_dotenv

from app.db import DEFAULT_MIGRATIONS_DIR, connect
from app.ingest.embedding_cache import load_embedding_from_db, save_embedding_to_db

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def test_migration_0003_rolled_back_idempotency_and_cache_roundtrip() -> None:
    """Option A: apply 0003 twice inside a rolled-back transaction (leaves live Neon untouched)."""
    url = _get_database_url()
    sql_path = DEFAULT_MIGRATIONS_DIR / "0003_accuracy_and_cache.sql"
    assert sql_path.exists()
    sql = sql_path.read_text(encoding="utf-8")

    with connect(url) as conn:
        try:
            with conn.cursor() as cur:
                # Apply twice to verify full idempotency.
                cur.execute(sql)
                cur.execute(sql)

                cur.execute(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE schemaname = 'public'
                      AND indexname IN (
                          'facts_card_id_date_created_idx',
                          'facts_card_id_status_date_created_idx',
                          'facts_card_id_lane_idx',
                          'sources_card_id_date_created_idx',
                          'facts_tsv_gin_idx',
                          'facts_card_id_embedding_model_idx',
                          'facts_audit_card_id_created_idx',
                          'facts_audit_fact_id_created_idx'
                      )
                    """
                )
                assert len(cur.fetchall()) == 8

                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name IN ('embedding_cache', 'facts_audit')
                    """
                )
                assert {r[0] for r in cur.fetchall()} == {"embedding_cache", "facts_audit"}

                # Test generated tsv + model metadata + confirm provenance + facts_audit.
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'm0003') RETURNING id",
                    (f"m0003-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body, external_etag, pr_merged)
                    VALUES (%s, 'github_pr', 'PR', '@a', %s, %s, 'body', '"etag-1"', true)
                    RETURNING id
                    """,
                    (card_id, date(2026, 1, 1), f"https://github.com/acme/repo/pull/{uuid4().hex[:6]}"),
                )
                src_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body, html_url, author_association, review_state, content_hash)
                    VALUES (%s, 'review:1', '@a', %s, 'Use Redis.', 'https://github.com/acme/repo/pull/1#pullrequestreview-1', 'OWNER', 'APPROVED', 'abc123')
                    RETURNING id
                    """,
                    (src_id, datetime(2026, 1, 1, tzinfo=timezone.utc)),
                )
                msg_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        embedding_model, embedding_dim, confirmed_count
                    )
                    VALUES (%s, %s, %s, 'Use Redis cache', 'cache', '@a', %s,
                            'live', 'Use Redis.', 0, 10, true, 'gemini-embedding-001', 1536, 1)
                    RETURNING id, tsv::text
                    """,
                    (card_id, src_id, msg_id, date(2026, 1, 1)),
                )
                fact_id, tsv_text = cur.fetchone()
                assert "redi" in tsv_text

                cur.execute(
                    """
                    INSERT INTO facts_audit (fact_id, card_id, event_type, actor, detail)
                    VALUES (%s, %s, 'created', 'human', '{"source":"test"}'::jsonb)
                    """,
                    (fact_id, card_id),
                )

            # Test persistent embedding_cache round-trip inside the same rolled-back tx.
            key = ("use redis cache", "gemini-embedding-001", 3)
            save_embedding_to_db(conn, key, [0.5, 0.5, 0.0])
            loaded = load_embedding_from_db(conn, key)
            assert loaded == pytest.approx([0.5, 0.5, 0.0], abs=1e-6)
        finally:
            conn.rollback()
