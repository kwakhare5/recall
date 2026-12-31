from __future__ import annotations

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def connect(database_url: str, *, connect_timeout: int = 10) -> psycopg.Connection:
    """Open a psycopg v3 connection safe for Neon's pooled transaction mode."""
    return psycopg.connect(
        database_url,
        prepare_threshold=None,
        connect_timeout=connect_timeout,
    )


def has_v3_schema(conn: psycopg.Connection) -> bool:
    """Return True when migration 0003 objects are visible in the current transaction."""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.facts_audit') IS NOT NULL")
        row = cur.fetchone()
    return row is not None and row[0] is True


def has_v4_schema(conn: psycopg.Connection) -> bool:
    """Return True when migration 0004 objects are visible in the current transaction."""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.ingest_runs') IS NOT NULL")
        row = cur.fetchone()
    return row is not None and row[0] is True


def create_pool(
    database_url: str,
    *,
    min_size: int = 0,
    max_size: int = 10,
    timeout: float = 10.0,
    connect_timeout: int = 10,
    open: bool = False,
) -> ConnectionPool:
    """Create a psycopg_pool ConnectionPool safe for Neon's pooled transaction mode."""
    return ConnectionPool(
        conninfo=database_url,
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        open=open,
        check=ConnectionPool.check_connection,
        kwargs={
            "prepare_threshold": None,
            "connect_timeout": connect_timeout,
        },
    )


def run_migrations(
    database_url: str,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> list[str]:
    """Apply numbered SQL migrations in order and return filenames newly applied."""
    sql_files = sorted(migrations_dir.glob("*.sql"))
    applied: list[str] = []

    with connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    filename text PRIMARY KEY,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute("SELECT filename FROM schema_migrations")
            already_applied = {row[0] for row in cur.fetchall()}

        conn.commit()

        for sql_file in sql_files:
            if sql_file.name in already_applied:
                continue
            sql = sql_file.read_text(encoding="utf-8")
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s)",
                    (sql_file.name,),
                )
            conn.commit()
            applied.append(sql_file.name)

    return applied


if __name__ == "__main__":
    if DEFAULT_ENV_PATH.exists():
        load_dotenv(DEFAULT_ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("Missing required environment variable: DATABASE_URL")
    newly_applied = run_migrations(url)
    print(f"Applied migrations: {newly_applied}")
