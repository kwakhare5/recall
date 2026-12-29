from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from dotenv import load_dotenv

from app.db import DEFAULT_MIGRATIONS_DIR, connect, create_pool, run_migrations

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def test_migration_0002_is_idempotent_and_defines_columns_and_indexes() -> None:
    migration_path = DEFAULT_MIGRATIONS_DIR / "0002_hardening_indexes_and_kill_provenance.sql"
    assert migration_path.exists()
    sql = migration_path.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS killed_reason text" in sql
    assert "ADD COLUMN IF NOT EXISTS killed_on_date date" in sql
    assert "CREATE INDEX IF NOT EXISTS facts_card_id_status_idx" in sql
    assert "ON facts (card_id, status)" in sql
    assert "CREATE INDEX IF NOT EXISTS facts_conflict_group_id_idx" in sql
    assert "ON facts (conflict_group_id)" in sql
    assert "WHERE conflict_group_id IS NOT NULL" in sql
    assert "CREATE INDEX IF NOT EXISTS source_messages_source_id_idx" in sql
    assert "ON source_messages (source_id)" in sql
    assert "CREATE INDEX IF NOT EXISTS facts_embedding_hnsw_cosine_idx" in sql
    assert "USING hnsw (embedding vector_cosine_ops)" in sql
    assert "WHERE embedding IS NOT NULL" in sql


def test_create_pool_uses_neon_safe_defaults_and_lifecycle() -> None:
    pool = create_pool("postgresql://user:pass@127.0.0.1:1/recall")
    try:
        assert pool.kwargs.get("prepare_threshold") is None
        assert pool.closed is True
        assert pool.min_size == 0
        pool.open(wait=False)
        assert pool.closed is False
    finally:
        pool.close()
    assert pool.closed is True


def test_migrations_are_idempotent_and_constraints_hold() -> None:
    url = _get_database_url()

    # Running migrations twice must succeed and apply nothing on the second pass.
    run_migrations(url)
    assert run_migrations(url) == []

    with connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            assert cur.fetchone() == ("vector",)

            cur.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name IN ('cards', 'sources', 'source_messages', 'facts', 'schema_migrations')
                """
            )
            tables = {row[0] for row in cur.fetchall()}
            assert tables == {"cards", "sources", "source_messages", "facts", "schema_migrations"}

            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'facts'
                  AND column_name IN ('killed_reason', 'killed_on_date')
                """
            )
            assert {row[0] for row in cur.fetchall()} == {"killed_reason", "killed_on_date"}

            cur.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND indexname IN (
                      'facts_card_id_status_idx',
                      'facts_conflict_group_id_idx',
                      'source_messages_source_id_idx',
                      'facts_embedding_hnsw_cosine_idx'
                  )
                """
            )
            assert {row[0] for row in cur.fetchall()} == {
                "facts_card_id_status_idx",
                "facts_conflict_group_id_idx",
                "source_messages_source_id_idx",
                "facts_embedding_hnsw_cosine_idx",
            }

            # Insert test rows inside a rolled-back transaction to verify constraints cleanly.
            tag = uuid4().hex
            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, %s) RETURNING id",
                (f"test-card-{tag}", "constraint check"),
            )
            card_id = cur.fetchone()[0]

            test_url = f"https://github.com/example/repo/issues/{tag}"
            cur.execute(
                """
                INSERT INTO sources (card_id, kind, title, author, date, url, body)
                VALUES (%s, 'github_issue', 'Test issue', '@tester', %s, %s, 'hello world')
                RETURNING id
                """,
                (card_id, date(2026, 1, 14), test_url),
            )
            source_id = cur.fetchone()[0]

            # Duplicate (card_id, url) must fail.
            with pytest.raises(psycopg.errors.UniqueViolation):
                cur.execute("SAVEPOINT sp_dup_url")
                try:
                    cur.execute(
                        """
                        INSERT INTO sources (card_id, kind, title, author, date, url, body)
                        VALUES (%s, 'github_issue', 'Dup issue', '@tester', %s, %s, 'dup')
                        """,
                        (card_id, date(2026, 1, 14), test_url),
                    )
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_dup_url")
                    raise

            cur.execute(
                """
                INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                VALUES (%s, 'issue:1', '@tester', %s, 'Use Postgres.')
                RETURNING id
                """,
                (source_id, datetime(2026, 1, 14, tzinfo=timezone.utc)),
            )
            message_id = cur.fetchone()[0]

            # Invalid evidence offset combo (unverified with non-null start) must fail.
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute("SAVEPOINT sp_bad_offset")
                try:
                    cur.execute(
                        """
                        INSERT INTO facts (
                            card_id, source_id, source_message_id, claim, lane, author, date,
                            status, evidence_quote, evidence_start, evidence_end, evidence_verified
                        )
                        VALUES (
                            %s, %s, %s, 'Use Postgres', 'db', '@tester', %s,
                            'live', 'Use Postgres.', 0, NULL, false
                        )
                        """,
                        (card_id, source_id, message_id, date(2026, 1, 14)),
                    )
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_bad_offset")
                    raise

            # Valid verified fact succeeds.
            cur.execute(
                """
                INSERT INTO facts (
                    card_id, source_id, source_message_id, claim, lane, author, date,
                    status, evidence_quote, evidence_start, evidence_end, evidence_verified
                )
                VALUES (
                    %s, %s, %s, 'Use Postgres', 'db', '@tester', %s,
                    'live', 'Use Postgres.', 0, 13, true
                )
                """,
                (card_id, source_id, message_id, date(2026, 1, 14)),
            )

        conn.rollback()
