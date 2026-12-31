from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import psycopg
import uvicorn
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api import get_db, get_http_client  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import connect  # noqa: E402
from app.main import create_app  # noqa: E402

ENV_PATH = BACKEND_DIR / ".env"
HOST = os.getenv("E2E_BACKEND_HOST", "127.0.0.1")
PORT = int(os.getenv("E2E_BACKEND_PORT", "8010"))
API_KEY = os.getenv("RECALL_API_KEY", "e2e-local-proxy-secret")
SIGNING_SECRET = os.getenv("PROPOSAL_SIGNING_SECRET", "e2e-local-signing-secret")


def _basis_vec(index: int, dim: int = 1536) -> list[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def _embed_for_text(text: str) -> list[float]:
    lowered = text.lower()
    if "cookie" in lowered or "jwt" in lowered or "session" in lowered:
        return _basis_vec(0)
    if "tuesday" in lowered or "deploy" in lowered:
        return _basis_vec(1)
    if "redis" in lowered or "cache" in lowered:
        return _basis_vec(2)
    return _basis_vec(3)


def _mock_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "generativelanguage.googleapis.com" in url:
        req_body = json.loads(request.content.decode("utf-8"))
        embeddings = []
        for item in req_body.get("requests", []):
            text = item["content"]["parts"][0]["text"]
            embeddings.append({"values": _embed_for_text(text)})
        return httpx.Response(200, json={"embeddings": embeddings})

    body = json.loads(request.content.decode("utf-8"))
    system_msg = body["messages"][0]["content"].lower()
    user_payload = json.loads(body["messages"][1]["content"])

    if "extract atomic project claims" in system_msg:
        msg = user_payload["messages"][0]
        raw = msg["body"]
        msg_id = msg["source_message_id"]
        facts = []
        if "Use session cookies." in raw:
            facts.append(
                {
                    "source_message_id": msg_id,
                    "claim": "Use session cookies",
                    "lane": "auth",
                    "author": "@maya",
                    "date": "2026-01-10",
                    "evidence_quote": "Use session cookies.",
                }
            )
        elif "Use stateless JWT tokens." in raw:
            facts.append(
                {
                    "source_message_id": msg_id,
                    "claim": "Use stateless JWT tokens",
                    "lane": "auth",
                    "author": "@sam",
                    "date": "2026-01-12",
                    "evidence_quote": "Use stateless JWT tokens.",
                }
            )
        elif "Deploy on Tuesdays." in raw:
            facts.append(
                {
                    "source_message_id": msg_id,
                    "claim": "Deploy on Tuesdays",
                    "lane": "deploy",
                    "author": "@maya",
                    "date": "2026-01-13",
                    "evidence_quote": "Deploy on Tuesdays.",
                }
            )
        elif "Cache responses in Redis." in raw:
            facts.append(
                {
                    "source_message_id": msg_id,
                    "claim": "Cache responses in Redis",
                    "lane": "cache",
                    "author": "@alex",
                    "date": "2026-01-14",
                    "evidence_quote": "Cache responses in Redis.",
                }
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"facts": facts})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
            },
        )

    # Judge handler (batch or single).
    if "items" in user_payload:
        judgments = []
        for item in user_payload["items"]:
            candidates = item.get("existing_candidates", [])
            claim_text = item.get("new_fact", {}).get("claim", item.get("claim", ""))
            if candidates and "jwt" in claim_text.lower():
                judgments.append(
                    {
                        "id": item["id"],
                        "judgment": "conflict",
                        "target_fact_id": candidates[0]["id"],
                        "reason": "JWTs clash with session cookies.",
                    }
                )
            else:
                judgments.append(
                    {
                        "id": item["id"],
                        "judgment": "unrelated",
                        "target_fact_id": None,
                        "reason": "No conflicting claim.",
                    }
                )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"judgments": judgments})}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 25, "total_tokens": 105},
            },
        )

    candidates = user_payload.get("existing_candidates", [])
    claim_text = user_payload.get("new_fact", {}).get("claim", user_payload.get("claim", ""))
    if candidates and "jwt" in claim_text.lower():
        decision = {
            "judgment": "conflict",
            "target_fact_id": candidates[0]["id"],
            "reason": "JWTs clash with session cookies.",
        }
    else:
        decision = {
            "judgment": "unrelated",
            "target_fact_id": None,
            "reason": "No conflicting claim.",
        }
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(decision)}}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
        },
    )


def main() -> None:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Missing required environment variable: DATABASE_URL")

    # Single Neon Postgres connection with commit disabled; rolled back on shutdown.
    conn = connect(database_url)
    conn.commit = lambda: None  # type: ignore[method-assign]
    db_lock = threading.Lock()
    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_handler))

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="e2e-groq-unused",
        gemini_api_key="e2e-gemini-unused",
        extraction_model="e2e-extract",
        judgment_model="e2e-judge",
        embedding_dim=1536,
        cors_origins=("http://127.0.0.1:3100", "http://localhost:3100"),
        recall_api_key=API_KEY,
        auth_required_for_reads=True,
        proposal_signing_secret=SIGNING_SECRET,
        proposal_token_ttl_seconds=3600,
        rate_limit_ingest_per_min=100,
        rate_limit_write_per_min=200,
        rate_limit_read_per_min=400,
    )
    app = create_app(settings=settings, db_ping=lambda: None)

    def _override_db() -> Iterator[psycopg.Connection]:
        with db_lock:
            yield conn

    def _override_http() -> httpx.Client:
        return mock_http

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_http_client] = _override_http

    try:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
    finally:
        mock_http.close()
        try:
            conn.rollback()
        finally:
            conn.close()


if __name__ == "__main__":
    main()
