from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.api import get_db, get_http_client
from app.api.ingest import CommitProposal
from app.config import Settings
from app.db import connect
from app.ingest.commit import commit_accepted_proposals
from app.ingest.embedding_cache import embedding_cache
from app.ingest.github import compute_content_hash
from app.ingest.service import load_recent_source_messages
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


def test_conditional_304_since_versioned_edit_and_prior_messages_neon() -> None:
    url = _get_database_url()
    issue_num = uuid4().int % 900000 + 1000
    issue_url = f"https://github.com/acme/repo/issues/{issue_num}"

    state = {
        "mode": "initial",
        "etag": '"etag-v1"',
        "comment_body": "Use Redis for caching.",
        "seen_if_none_match": [],
        "seen_since": [],
        "extract_payloads": [],
        "llm_calls": 0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(request.url):
            if request.url.path.endswith("/comments"):
                state["seen_since"].append(request.url.params.get("since"))
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 701,
                            "body": state["comment_body"],
                            "user": {"login": "maya"},
                            "created_at": "2026-02-01T10:00:00Z",
                        }
                    ],
                )
            inm = request.headers.get("If-None-Match")
            state["seen_if_none_match"].append(inm)
            if state["mode"] == "not_modified" and inm == state["etag"]:
                return httpx.Response(304, headers={"ETag": state["etag"]})
            return httpx.Response(
                200,
                headers={"ETag": state["etag"]},
                json={
                    "id": 700,
                    "title": "Caching thread",
                    "body": "Initial caching proposal.",
                    "user": {"login": "dev"},
                    "created_at": "2026-01-31T10:00:00Z",
                },
            )

        state["llm_calls"] += 1
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"].lower()
        user_payload = json.loads(body["messages"][1]["content"])
        if "extract atomic project claims" not in sys_msg:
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
                                        "reason": "Edited comment replaces Redis with Valkey.",
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        state["extract_payloads"].append(user_payload)
        msgs = user_payload["messages"]
        target = msgs[-1]
        quote = "Use Valkey instead of Redis." if "Valkey" in target["body"] else target["body"]
        claim = "Use Valkey instead of Redis" if "Valkey" in target["body"] else "Use Redis for caching"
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
                                            "source_message_id": target["source_message_id"],
                                            "claim": claim,
                                            "lane": "cache",
                                            "evidence_quote": quote,
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="judge",
        extract_context_window=2,
        embedding_dim=1536,
    )
    embedding_cache.clear()

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        app = create_app(settings=settings, db_ping=lambda: None)
        mock_http = httpx.Client(transport=httpx.MockTransport(handler))

        def _override_db() -> Iterator[psycopg.Connection]:
            yield conn

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_http_client] = lambda: mock_http
        try:
            client = TestClient(app)
            card_id = client.post("/cards", json={"name": f"hooks-{uuid4().hex[:8]}"}).json()["id"]

            # 1) Initial import persists etag + content_hash
            r1 = client.post(f"/cards/{card_id}/ingest", json={"githubUrl": issue_url})
            assert r1.status_code == 200
            p1 = r1.json()["proposals"][0]
            assert r1.json()["notModified"] is False
            assert r1.json()["editedCount"] == 0
            assert state["seen_if_none_match"] == [None]
            assert state["seen_since"] == [None]

            # 2) Commit initial fact so we can prove its offsets stay intact after comment edit
            c1 = client.post(f"/cards/{card_id}/commit", json={"proposals": [p1]})
            assert c1.status_code == 200
            orig_fact_id = c1.json()["facts"][0]["id"]
            orig_msg_id = p1["sourceMessageId"]

            # 3) Unchanged re-import sends If-None-Match -> 304 fast path, 0 new LLM calls
            llm_before_304 = state["llm_calls"]
            state["mode"] = "not_modified"
            r2 = client.post(f"/cards/{card_id}/ingest", json={"githubUrl": issue_url})
            assert r2.status_code == 200
            assert r2.json()["notModified"] is True
            assert r2.json()["proposals"] == []
            assert state["seen_if_none_match"][-1] == '"etag-v1"'
            assert state["llm_calls"] == llm_before_304

            # 4) Edited comment -> sends since, appends versioned row, keeps original intact, loads prior_messages
            state["mode"] = "edited"
            state["etag"] = '"etag-v2"'
            state["comment_body"] = "Use Valkey instead of Redis."
            r3 = client.post(f"/cards/{card_id}/ingest", json={"githubUrl": issue_url})
            assert r3.status_code == 200
            body3 = r3.json()
            assert body3["editedCount"] == 1
            assert body3["notModified"] is False
            assert state["seen_since"][-1] == "2026-02-01T10:00:00Z"
            # Incremental re-import loaded prior_messages into context_only
            assert "context_only" in state["extract_payloads"][-1]
            ctx_ids = [m["source_message_id"] for m in state["extract_payloads"][-1]["context_only"]]
            assert orig_msg_id in ctx_ids

            edit_hash8 = compute_content_hash("Use Valkey instead of Redis.")[:8]
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT external_message_id, body FROM source_messages WHERE source_id = %s ORDER BY external_message_id",
                    (body3["sourceId"],),
                )
                msg_rows = dict(cur.fetchall())
                assert msg_rows["comment:701"] == "Use Redis for caching."
                assert msg_rows[f"comment:701:edit:{edit_hash8}"] == "Use Valkey instead of Redis."
                cur.execute(
                    "SELECT evidence_quote, evidence_verified, evidence_start, evidence_end FROM facts WHERE id = %s",
                    (orig_fact_id,),
                )
                ev_q, ev_ok, ev_s, ev_e = cur.fetchone()
                assert ev_q == "Use Redis for caching."
                assert ev_ok is True and ev_s == 0 and ev_e == len(ev_q)

            # 5) Re-importing same edited body again skips idempotently (0 new LLM calls)
            llm_before_r4 = state["llm_calls"]
            state["etag"] = '"etag-v3"'
            r4 = client.post(f"/cards/{card_id}/ingest", json={"githubUrl": issue_url})
            assert r4.status_code == 200
            assert r4.json()["editedCount"] == 0
            assert r4.json()["proposals"] == []
            assert state["llm_calls"] == llm_before_r4

            recent = load_recent_source_messages(conn, source_id=body3["sourceId"], limit=2)
            assert len(recent) == 2
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_direct_commit_accepted_proposals_uses_db_embedding_cache_neon() -> None:
    url = _get_database_url()
    embed_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal embed_calls
        embed_calls += 1
        return httpx.Response(200, json={"embeddings": [{"values": _basis_vec(3)}]})

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="judge",
        embedding_dim=1536,
    )
    claim = f"Unique direct cache claim {uuid4().hex[:10]}"
    embedding_cache.clear()

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                    (f"dbcache-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO sources (card_id, kind, title, author, date, url, body) VALUES (%s, 'call_note', 'N', '@a', %s, NULL, %s) RETURNING id",
                    (card_id, date(2026, 2, 1), claim),
                )
                src_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body) VALUES (%s, 'raw', '@a', %s, %s) RETURNING id",
                    (src_id, datetime(2026, 2, 1, tzinfo=timezone.utc), claim),
                )
                msg_id = cur.fetchone()[0]

            p = CommitProposal(
                id=str(uuid4()),
                sourceId=str(src_id),
                sourceMessageId=str(msg_id),
                claim=claim,
                lane="cache",
                author="@a",
                date="2026-02-01",
                evidenceQuote=claim,
                judgment="unrelated",
            )
            with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
                commit_accepted_proposals(
                    conn,
                    card_id=card_id,
                    proposals=[p],
                    settings=settings,
                    http_client=mock_http,
                )
                assert embed_calls == 1

                # Clear in-memory cache; second commit must hit Postgres embedding_cache (0 new HTTP calls)
                embedding_cache.clear()
                p2 = p.model_copy(update={"id": str(uuid4()), "claim": claim})
                commit_accepted_proposals(
                    conn,
                    card_id=card_id,
                    proposals=[p2],
                    settings=settings,
                    http_client=mock_http,
                )
                assert embed_calls == 1
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
