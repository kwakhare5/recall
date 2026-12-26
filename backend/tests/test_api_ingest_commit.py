from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db, get_http_client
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


def _basis_vec(index: int, dim: int = 1536) -> list[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def _make_client(
    conn: psycopg.Connection,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[TestClient, httpx.Client]:
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    app = create_app(settings=settings, db_ping=lambda: None)
    mock_http = httpx.Client(transport=httpx.MockTransport(handler))

    def _override_db() -> Iterator[psycopg.Connection]:
        yield conn

    def _override_http() -> httpx.Client:
        return mock_http

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_http_client] = _override_http
    return TestClient(app), mock_http


def test_ingest_raw_and_commit_kill_keep_both_conflict_and_forged_offsets() -> None:
    url = _get_database_url()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            calls.append("gemini")
            return httpx.Response(200, json={"embedding": {"values": _basis_vec(0)}})
        if "api.groq.com" in str(request.url):
            body = json.loads(request.content.decode("utf-8"))
            system_msg = body["messages"][0]["content"]
            user_payload = json.loads(body["messages"][1]["content"])
            if "extract atomic project decisions" in system_msg.lower():
                calls.append("groq_extract")
                msg = user_payload["messages"][0]
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "facts": [
                                                {
                                                    "source_message_id": msg["source_message_id"],
                                                    "claim": "Use JWTs for auth",
                                                    "lane": "auth",
                                                    "author": "@dev",
                                                    "date": "2026-01-03",
                                                    "evidence_quote": "Use JWTs for auth.",
                                                }
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )
            calls.append("groq_judge")
            target_id = user_payload["existing_candidates"][0]["id"]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "judgment": "kill",
                                        "target_fact_id": target_id,
                                        "reason": "Explicitly replaces old auth choice.",
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_client(conn, handler)
        try:
            card_id = client.post("/cards", json={"name": f"ingest-{uuid4().hex[:8]}"}).json()["id"]

            # 1) First raw ingest -> 0 candidates -> unrelated with no groq_judge call
            ingest_1 = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "Decision: Use JWTs for auth.",
                    "kind": "call_note",
                    "title": "Kickoff",
                    "author": "@dev",
                    "date": "2026-01-03",
                },
            )
            assert ingest_1.status_code == 200
            p1 = ingest_1.json()["proposals"][0]
            assert p1["judgment"] == "unrelated"
            assert p1["evidenceVerified"] is True
            assert p1["evidenceStart"] == 10
            assert "groq_judge" not in calls

            # Commit with forged offsets and a mismatched quote -> server re-verifies as unverified
            commit_1 = client.post(
                f"/cards/{card_id}/commit",
                json={
                    "proposals": [
                        {
                            **p1,
                            "evidenceQuote": "NOT IN SOURCE",
                            "evidenceStart": 0,
                            "evidenceEnd": 13,
                            "evidenceVerified": True,
                        }
                    ]
                },
            )
            assert commit_1.status_code == 200
            fact_1 = commit_1.json()["facts"][0]
            assert fact_1["status"] == "live"
            assert fact_1["evidenceVerified"] is False

            # 2) Second ingest finds fact_1 and judges 'kill'
            ingest_2 = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "Update: Use JWTs for auth.",
                    "kind": "call_note",
                    "title": "PR #42",
                    "author": "@maya",
                    "date": "2026-01-14",
                },
            )
            assert ingest_2.status_code == 200
            p2 = ingest_2.json()["proposals"][0]
            assert p2["judgment"] == "kill"
            assert p2["targetFactId"] == fact_1["id"]
            assert "groq_judge" in calls

            # Commit with keepBoth = true -> both stay live
            commit_keep_both = client.post(
                f"/cards/{card_id}/commit",
                json={"proposals": [{**p2, "claim": "Also support cookies", "keepBoth": True}]},
            )
            assert commit_keep_both.status_code == 200
            facts_kb = {f["id"]: f for f in commit_keep_both.json()["facts"]}
            assert facts_kb[fact_1["id"]]["status"] == "live"
            assert len(facts_kb) == 2

            # Commit with keepBoth = false -> kills fact_1
            commit_kill = client.post(
                f"/cards/{card_id}/commit",
                json={"proposals": [{**p2, "claim": "Use session cookies only", "keepBoth": False}]},
            )
            assert commit_kill.status_code == 200
            facts_after_kill = commit_kill.json()["facts"]
            by_id = {f["id"]: f for f in facts_after_kill}
            assert by_id[fact_1["id"]]["status"] == "dead"
            assert by_id[fact_1["id"]]["resolvedBy"] == "ai"
            killer_id = by_id[fact_1["id"]]["killedByFactId"]
            assert by_id[killer_id]["replacesFactId"] == fact_1["id"]

            # Commit conflict -> creates group; second conflict against same target reuses group
            c1 = client.post(
                f"/cards/{card_id}/commit",
                json={
                    "proposals": [
                        {
                            **p2,
                            "claim": "Keep JWT for mobile",
                            "judgment": "conflict",
                            "targetFactId": killer_id,
                        }
                    ]
                },
            )
            assert c1.status_code == 200
            by_id_c1 = {f["id"]: f for f in c1.json()["facts"]}
            gid = by_id_c1[killer_id]["conflictGroupId"]
            assert by_id_c1[killer_id]["status"] == "conflict"

            c2 = client.post(
                f"/cards/{card_id}/commit",
                json={
                    "proposals": [
                        {
                            **p2,
                            "claim": "Use OAuth tokens only",
                            "judgment": "conflict",
                            "targetFactId": killer_id,
                        }
                    ]
                },
            )
            assert c2.status_code == 200
            conflict_groups = {
                f["conflictGroupId"] for f in c2.json()["facts"] if f["status"] == "conflict"
            }
            assert conflict_groups == {gid}
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_ingest_github_reimport_skips_seen_messages_with_zero_llm_calls() -> None:
    url = _get_database_url()
    llm_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        if "api.github.com" in str(request.url):
            if request.url.path.endswith("/comments"):
                return httpx.Response(200, json=[])
            return httpx.Response(
                200,
                json={
                    "id": 1001,
                    "title": "Auth decision",
                    "body": "Use Postgres.",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                    "html_url": "https://github.com/acme/repo/issues/1",
                },
            )
        llm_calls += 1
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(200, json={"embedding": {"values": _basis_vec(0)}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"facts": []})}}]},
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_client(conn, handler)
        try:
            card_id = client.post("/cards", json={"name": f"gh-{uuid4().hex[:8]}"}).json()["id"]
            first = client.post(
                f"/cards/{card_id}/ingest",
                json={"githubUrl": "https://github.com/acme/repo/issues/1"},
            )
            assert first.status_code == 200
            assert llm_calls == 1

            second = client.post(
                f"/cards/{card_id}/ingest",
                json={"githubUrl": "https://github.com/acme/repo/issues/1"},
            )
            assert second.status_code == 200
            body = second.json()
            assert body["reusedSource"] is True
            assert body["skippedCount"] == 1
            assert body["proposals"] == []
            assert llm_calls == 1
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
