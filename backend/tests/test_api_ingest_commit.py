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
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        if "api.groq.com" in str(request.url):
            body = json.loads(request.content.decode("utf-8"))
            system_msg = body["messages"][0]["content"]
            user_payload = json.loads(body["messages"][1]["content"])
            if "extract atomic project claims" in system_msg.lower():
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
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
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


def _make_tracked_client(
    conn: psycopg.Connection,
    handler: Callable[[httpx.Request], httpx.Response],
    checkout_counter: dict[str, int] | None = None,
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
        if checkout_counter is not None:
            checkout_counter["open"] += 1
        try:
            yield conn
        finally:
            if checkout_counter is not None:
                checkout_counter["open"] -= 1

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_http_client] = lambda: mock_http
    return TestClient(app), mock_http


def test_failed_ingest_does_not_persist_messages_and_releases_db_during_http() -> None:
    from app.ingest.workflow import _embedding_cache

    url = _get_database_url()
    _embedding_cache.clear()
    extract_attempt = {"n": 0}
    checkout_counter = {"open": 0}
    checkouts_during_http: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        checkouts_during_http.append(checkout_counter["open"])
        if "api.github.com" in str(request.url):
            if request.url.path.endswith("/comments"):
                return httpx.Response(200, json=[])
            return httpx.Response(
                200,
                json={
                    "id": 500,
                    "title": "Cache decision",
                    "body": "Use Redis for caching.",
                    "user": {"login": "maya"},
                    "created_at": "2026-02-01T10:00:00Z",
                },
            )
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        extract_attempt["n"] += 1
        if extract_attempt["n"] == 1:
            return httpx.Response(400, json={"error": {"message": "bad request boom"}})
        body = json.loads(request.content.decode("utf-8"))
        msg = json.loads(body["messages"][1]["content"])["messages"][0]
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
                                            "claim": "Use Redis for caching",
                                            "lane": "cache",
                                            "evidence_quote": "Use Redis for caching.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_tracked_client(conn, handler, checkout_counter)
        try:
            card_id = client.post("/cards", json={"name": f"fail-{uuid4().hex[:8]}"}).json()["id"]
            first = client.post(
                f"/cards/{card_id}/ingest",
                json={"githubUrl": "https://github.com/acme/repo/issues/500"},
            )
            assert first.status_code == 502
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM sources WHERE card_id = %s", (card_id,))
                assert cur.fetchone()[0] == 0
                cur.execute(
                    "SELECT COUNT(*) FROM source_messages sm JOIN sources s ON s.id = sm.source_id WHERE s.card_id = %s",
                    (card_id,),
                )
                assert cur.fetchone()[0] == 0
            assert all(c == 0 for c in checkouts_during_http)

            retry = client.post(
                f"/cards/{card_id}/ingest",
                json={"githubUrl": "https://github.com/acme/repo/issues/500"},
            )
            assert retry.status_code == 200
            proposals = retry.json()["proposals"]
            assert len(proposals) == 1
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM sources WHERE card_id = %s", (card_id,))
                src_rows = cur.fetchall()
                assert len(src_rows) == 1
                cur.execute(
                    "SELECT sm.id FROM source_messages sm JOIN sources s ON s.id = sm.source_id WHERE s.card_id = %s",
                    (card_id,),
                )
                msg_rows = cur.fetchall()
                assert len(msg_rows) == 1
            assert proposals[0]["sourceId"] == str(src_rows[0][0])
            assert proposals[0]["sourceMessageId"] == str(msg_rows[0][0])
            assert all(c == 0 for c in checkouts_during_http)
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_same_batch_proposals_are_judged_and_committed_against_each_other() -> None:
    from datetime import date

    from app.ingest.workflow import _embedding_cache

    url = _get_database_url()
    _embedding_cache.clear()
    judge_seen_candidates: list[list[dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(request.url):
            if request.url.path.endswith("/comments"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 202,
                            "body": "Actually switch cache to Memcached.",
                            "user": {"login": "dev"},
                            "created_at": "2026-02-02T10:00:00Z",
                        }
                    ],
                )
            return httpx.Response(
                200,
                json={
                    "id": 201,
                    "title": "Cache thread",
                    "body": "Use Redis for cache.",
                    "user": {"login": "maya"},
                    "created_at": "2026-02-01T10:00:00Z",
                },
            )
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        body = json.loads(request.content.decode("utf-8"))
        system_msg = body["messages"][0]["content"]
        user_payload = json.loads(body["messages"][1]["content"])
        if "extract atomic project claims" in system_msg.lower():
            msgs = user_payload["messages"]
            # Return out of chronological order to verify strict chronological sorting.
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
                                                "source_message_id": msgs[1]["source_message_id"],
                                                "claim": "Switch cache to Memcached",
                                                "lane": "cache",
                                                "evidence_quote": "Actually switch cache to Memcached.",
                                            },
                                            {
                                                "source_message_id": msgs[0]["source_message_id"],
                                                "claim": "Use Redis for cache",
                                                "lane": "cache",
                                                "evidence_quote": "Use Redis for cache.",
                                            },
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        candidates = user_payload["existing_candidates"]
        judge_seen_candidates.append(candidates)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "kill",
                                    "target_fact_id": candidates[0]["id"],
                                    "reason": "Explicitly switches away from Redis.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_client(conn, handler)
        try:
            card_id = client.post("/cards", json={"name": f"batch-{uuid4().hex[:8]}"}).json()["id"]
            ingest = client.post(
                f"/cards/{card_id}/ingest",
                json={"githubUrl": "https://github.com/acme/repo/issues/201"},
            )
            assert ingest.status_code == 200
            proposals = ingest.json()["proposals"]
            assert len(proposals) == 2
            assert proposals[0]["claim"] == "Use Redis for cache"
            assert proposals[0]["judgment"] == "unrelated"
            assert proposals[1]["claim"] == "Switch cache to Memcached"
            assert proposals[1]["judgment"] == "kill"
            assert proposals[1]["targetFactId"] == proposals[0]["id"]
            assert len(judge_seen_candidates) == 1
            assert judge_seen_candidates[0][0]["id"] == proposals[0]["id"]

            commit = client.post(f"/cards/{card_id}/commit", json={"proposals": proposals})
            assert commit.status_code == 200
            facts_by_claim = {f["claim"]: f for f in commit.json()["facts"]}
            old_fact = facts_by_claim["Use Redis for cache"]
            new_fact = facts_by_claim["Switch cache to Memcached"]
            assert old_fact["status"] == "dead"
            assert old_fact["killedByFactId"] == new_fact["id"]
            assert old_fact["killedReason"] == "Explicitly switches away from Redis."
            assert old_fact["killedOnDate"] == date(2026, 2, 2).isoformat()
            assert new_fact["status"] == "live"
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_orphan_conflict_promotion_and_embedding_cache_reuse() -> None:
    from datetime import date

    from app.ingest.workflow import _embedding_cache

    url = _get_database_url()
    _embedding_cache.clear()
    embed_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            for item in req_body["requests"]:
                embed_calls.append(item["content"]["parts"][0]["text"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in req_body["requests"]]},
            )
        body = json.loads(request.content.decode("utf-8"))
        msg = json.loads(body["messages"][1]["content"])["messages"][0]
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
                                            "claim": "Use Redis for cache",
                                            "lane": "cache",
                                            "evidence_quote": "Use Redis for cache.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_client(conn, handler)
        try:
            card_id = client.post("/cards", json={"name": f"orphan-{uuid4().hex[:8]}"}).json()["id"]
            ingest = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "Use Redis for cache.",
                    "kind": "call_note",
                    "title": "Note",
                    "author": "@maya",
                    "date": "2026-02-01",
                },
            )
            assert ingest.status_code == 200
            p = ingest.json()["proposals"][0]
            assert embed_calls == ["Use Redis for cache"]

            # Unchanged claim reuses cached embedding (0 new embed calls).
            commit_same = client.post(f"/cards/{card_id}/commit", json={"proposals": [p]})
            assert commit_same.status_code == 200
            assert embed_calls == ["Use Redis for cache"]

            # Edited claim triggers a fresh embed call.
            edited = {**p, "claim": "Use Redis Cluster for cache"}
            commit_edited = client.post(f"/cards/{card_id}/commit", json={"proposals": [edited]})
            assert commit_edited.status_code == 200
            assert embed_calls == ["Use Redis for cache", "Use Redis Cluster for cache"]

            # Seed a 2-member conflict group; killing one promotes the survivor to live.
            gid = uuid4()
            fa_id, fb_id = uuid4(), uuid4()
            with conn.cursor() as cur:
                for fid, claim in ((fa_id, "Option A"), (fb_id, "Option B")):
                    cur.execute(
                        """
                        INSERT INTO facts (
                            id, card_id, source_id, source_message_id, claim, lane, author, date,
                            status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                            conflict_group_id
                        )
                        VALUES (%s, %s, %s, %s, %s, 'cache', '@maya', %s,
                                'conflict', 'Use Redis for cache.', 0, 20, true, %s)
                        """,
                        (fid, card_id, p["sourceId"], p["sourceMessageId"], claim, date(2026, 1, 10), gid),
                    )

            kill_a = {
                **p,
                "claim": "Replace Option A with Redis",
                "date": "2026-02-10",
                "judgment": "kill",
                "targetFactId": str(fa_id),
                "reason": "Option A was deprecated.",
                "keepBoth": False,
            }
            res_kill = client.post(f"/cards/{card_id}/commit", json={"proposals": [kill_a]})
            assert res_kill.status_code == 200
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, status, conflict_group_id, killed_reason, killed_on_date FROM facts WHERE id = ANY(%s)",
                    ([fa_id, fb_id],),
                )
                rows = {r[0]: r for r in cur.fetchall()}
            assert rows[fa_id][1] == "dead"
            assert rows[fa_id][2] is None
            assert rows[fa_id][3] == "Option A was deprecated."
            assert rows[fa_id][4] == date(2026, 2, 10)
            assert rows[fb_id][1] == "live"
            assert rows[fb_id][2] is None
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_build_proposals_batches_embeddings_and_preserves_chronological_order() -> None:
    from datetime import datetime, timezone

    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _cache_key, _embedding_cache, build_proposals

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id=f"m{i}",
            source_id=source_id,
            external_message_id=f"comment:{i}",
            author="@dev",
            posted_at=datetime(2026, 2, i, 10, 0, tzinfo=timezone.utc),
            body=f"Decision {i}.",
        )
        for i in range(1, 6)
    ]
    vec_by_claim = {f"Claim {i}": _basis_vec(i) for i in range(1, 6)}
    # Make Claim 1 and Claim 5 share vector 0 so Claim 5 judges against Claim 1.
    vec_by_claim["Claim 1"] = _basis_vec(0)
    vec_by_claim["Claim 5"] = _basis_vec(0)

    embed_batch_sizes: list[int] = []
    judge_targets: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            reqs = req_body["requests"]
            embed_batch_sizes.append(len(reqs))
            return httpx.Response(
                200,
                json={
                    "embeddings": [
                        {"values": vec_by_claim[item["content"]["parts"][0]["text"]]}
                        for item in reqs
                    ]
                },
            )

        body = json.loads(request.content.decode("utf-8"))
        system_msg = body["messages"][0]["content"]
        user_payload = json.loads(body["messages"][1]["content"])
        if "extract atomic project claims" in system_msg.lower():
            # Return candidates out of chronological order.
            reversed_facts = [
                {
                    "source_message_id": f"m{i}",
                    "claim": f"Claim {i}",
                    "lane": "general",
                    "author": "@dev",
                    "date": f"2026-02-0{i}",
                    "evidence_quote": f"Decision {i}.",
                }
                for i in (5, 3, 1, 4, 2)
            ]
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"facts": reversed_facts})}}]},
            )
        candidates = user_payload["existing_candidates"]
        judge_targets.append([c["claim"] for c in candidates])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "kill",
                                    "target_fact_id": candidates[0]["id"],
                                    "reason": "Replaces Claim 1.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
        extract_batch_size=5,
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        run_1 = build_proposals(
            None,
            card_id=card_id,
            source_id=source_id,
            source_label="Thread",
            new_messages=messages,
            settings=settings,
            http_client=mock_http,
        )
        run_2 = build_proposals(
            None,
            card_id=card_id,
            source_id=source_id,
            source_label="Thread",
            new_messages=messages,
            settings=settings,
            http_client=mock_http,
        )

    assert embed_batch_sizes == [5]
    assert [p["claim"] for p in run_1] == [f"Claim {i}" for i in range(1, 6)]
    assert [p["claim"] for p in run_2] == [f"Claim {i}" for i in range(1, 6)]
    assert run_1[4]["judgment"] == "kill"
    assert run_1[4]["targetFactId"] == run_1[0]["id"]
    assert run_2[4]["judgment"] == "kill"
    assert run_2[4]["targetFactId"] == run_2[0]["id"]
    assert judge_targets == [["Claim 1"], ["Claim 1"]]
    for claim, expected_vec in vec_by_claim.items():
        cached = _embedding_cache.get(_cache_key(card_id, claim, settings))
        assert cached == expected_vec


def test_build_proposals_propagates_embedding_error() -> None:
    from datetime import datetime, timezone

    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals

    _embedding_cache.clear()

    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id=f"m{i}",
            source_id=source_id,
            external_message_id=f"comment:{i}",
            author="@dev",
            posted_at=datetime(2026, 2, i, 10, 0, tzinfo=timezone.utc),
            body=f"Decision {i}.",
        )
        for i in (1, 2, 3)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            texts = [item["content"]["parts"][0]["text"] for item in req_body["requests"]]
            if "Claim 2" in texts:
                return httpx.Response(500, json={"error": {"message": "embed failed"}})
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in texts]},
            )
        facts = [
            {
                "source_message_id": f"m{i}",
                "claim": f"Claim {i}",
                "lane": "general",
                "author": "@dev",
                "date": f"2026-02-0{i}",
                "evidence_quote": f"Decision {i}.",
            }
            for i in (1, 2, 3)
        ]
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"facts": facts})}}]},
        )

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        with pytest.raises(httpx.HTTPStatusError):
            build_proposals(
                None,
                card_id=uuid4(),
                source_id=source_id,
                source_label="Thread",
                new_messages=messages,
                settings=settings,
                http_client=mock_http,
            )


def test_commit_demotes_accepted_proposal_targeting_rejected_same_batch_proposal() -> None:
    from app.ingest.workflow import _embedding_cache

    url = _get_database_url()
    _embedding_cache.clear()

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        body = json.loads(request.content.decode("utf-8"))
        msg = json.loads(body["messages"][1]["content"])["messages"][0]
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
                                            "claim": "Use Redis for cache",
                                            "lane": "cache",
                                            "evidence_quote": "Use Redis for cache.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        client, mock_http = _make_client(conn, handler)
        try:
            card_id = client.post("/cards", json={"name": f"demote-{uuid4().hex[:8]}"}).json()["id"]
            ingest = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "Use Redis for cache.",
                    "kind": "call_note",
                    "title": "Note",
                    "author": "@maya",
                    "date": "2026-02-01",
                },
            )
            assert ingest.status_code == 200
            base = ingest.json()["proposals"][0]

            rejected_id = str(uuid4())
            accepted_kill = {
                **base,
                "id": str(uuid4()),
                "claim": "Switch cache to Memcached",
                "judgment": "kill",
                "targetFactId": rejected_id,
                "accepted": True,
            }
            accepted_conflict = {
                **base,
                "id": str(uuid4()),
                "claim": "Maybe use Valkey",
                "judgment": "conflict",
                "targetFactId": rejected_id,
                "accepted": True,
            }
            rejected = {**base, "id": rejected_id, "accepted": False}

            commit = client.post(
                f"/cards/{card_id}/commit",
                json={"proposals": [rejected, accepted_kill, accepted_conflict]},
            )
            assert commit.status_code == 200
            facts_by_claim = {f["claim"]: f for f in commit.json()["facts"]}
            assert set(facts_by_claim.keys()) == {"Switch cache to Memcached", "Maybe use Valkey"}
            for fact in facts_by_claim.values():
                assert fact["status"] == "live"
                assert fact.get("replacesFactId") is None
                assert fact.get("conflictGroupId") is None
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT replaces_fact_id, conflict_group_id FROM facts WHERE card_id = %s",
                    (card_id,),
                )
                for replaces_id, group_id in cur.fetchall():
                    assert replaces_id is None
                    assert group_id is None

            # Foreign/unknown UUID target must still return 400.
            unknown_target = {
                **base,
                "id": str(uuid4()),
                "claim": "Kill unknown fact",
                "judgment": "kill",
                "targetFactId": str(uuid4()),
                "accepted": True,
            }
            bad_commit = client.post(f"/cards/{card_id}/commit", json={"proposals": [unknown_target]})
            assert bad_commit.status_code == 400
        finally:
            mock_http.close()
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_build_proposals_promotes_db_orphan_and_tracks_usage_out() -> None:
    from datetime import date, datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals
    from app.judge.engine import JudgmentResult
    from app.judge.lookup import NeighborFact

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="comment:1",
            author="@dev",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Kill option A.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Conflict with option B.",
        ),
    ]
    db_a = NeighborFact(
        id="db-a",
        claim="Option A",
        lane="cache",
        author="@maya",
        date=date(2026, 1, 1),
        status="conflict",
        evidence_quote="Option A",
        conflict_group_id="gid-1",
        similarity=0.95,
    )
    db_b = NeighborFact(
        id="db-b",
        claim="Option B",
        lane="cache",
        author="@maya",
        date=date(2026, 1, 2),
        status="conflict",
        evidence_quote="Option B",
        conflict_group_id="gid-1",
        similarity=0.92,
    )
    seen_db_b_states: list[tuple[str, str | None]] = []

    def fake_extract(msgs, *, api_key, model, usage_out=None):
        if usage_out is not None:
            usage_out["prompt_tokens"] = 80
            usage_out["completion_tokens"] = 20
        return [
            CandidateFact("m1", "Replace A", "cache", "@dev", "2026-02-01", "Kill option A.", 0, 14, True),
            CandidateFact("m2", "Challenge B", "cache", "@dev", "2026-02-02", "Conflict with option B.", 0, 23, True),
        ]

    def fake_judge(
        *,
        claim,
        author,
        date,
        candidates,
        api_key,
        model,
        evidence_quote="",
        message_kind="raw",
        usage_out=None,
    ):
        if usage_out is not None:
            usage_out["prompt_tokens"] = 30
            usage_out["completion_tokens"] = 10
        if claim == "Replace A":
            return JudgmentResult(judgment="kill", target_fact_id="db-a", reason="Kills A.")
        b_cand = next(c for c in candidates if c.id == "db-b")
        seen_db_b_states.append((b_cand.status, b_cand.conflict_group_id))
        return JudgmentResult(judgment="conflict", target_fact_id="db-b", reason="Clashes with B.")

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    usage: dict[str, int] = {}
    proposals = build_proposals(
        None,
        card_id=card_id,
        source_id=source_id,
        source_label="Thread",
        new_messages=messages,
        settings=settings,
        usage_out=usage,
        find_neighbors=lambda _vec: [db_a, db_b],
        extract_fn=fake_extract,
        embed_fn=lambda *_, **__: _basis_vec(0),
        judge_fn=fake_judge,
    )

    assert len(proposals) == 2
    assert seen_db_b_states == [("live", None)]
    assert usage == {"prompt_tokens": 140, "completion_tokens": 40, "total_tokens": 180}


def test_build_proposals_promotes_overlay_orphan_when_db_conflict_member_killed() -> None:
    from datetime import date, datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals
    from app.judge.engine import JudgmentResult
    from app.judge.lookup import NeighborFact

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="comment:1",
            author="@dev",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Conflict with A.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Kill A.",
        ),
        StoredMessage(
            id="m3",
            source_id=source_id,
            external_message_id="comment:3",
            author="@dev",
            posted_at=datetime(2026, 2, 3, 10, 0, tzinfo=timezone.utc),
            body="Check overlay member.",
        ),
    ]
    db_a = NeighborFact(
        id="db-a",
        claim="Option A",
        lane="cache",
        author="@maya",
        date=date(2026, 1, 1),
        status="conflict",
        evidence_quote="Option A",
        conflict_group_id="gid-1",
        similarity=0.95,
    )
    seen_overlay_states: list[tuple[str, str | None]] = []

    def fake_extract(msgs, *, api_key, model):
        return [
            CandidateFact("m1", "Option C", "cache", "@dev", "2026-02-01", "Conflict with A.", 0, 16, True),
            CandidateFact("m2", "Kill A", "cache", "@dev", "2026-02-02", "Kill A.", 0, 7, True),
            CandidateFact("m3", "Check C", "cache", "@dev", "2026-02-03", "Check overlay member.", 0, 21, True),
        ]

    def fake_judge(
        *,
        claim,
        author,
        date,
        candidates,
        api_key,
        model,
        evidence_quote="",
        message_kind="raw",
    ):
        if claim == "Option C":
            return JudgmentResult(judgment="conflict", target_fact_id="db-a", reason="Conflicts with A.")
        if claim == "Kill A":
            return JudgmentResult(judgment="kill", target_fact_id="db-a", reason="Kills A.")
        c_cand = next(c for c in candidates if c.claim == "Option C")
        seen_overlay_states.append((c_cand.status, c_cand.conflict_group_id))
        return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="ok")

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    build_proposals(
        None,
        card_id=card_id,
        source_id=source_id,
        source_label="Thread",
        new_messages=messages,
        settings=settings,
        find_neighbors=lambda _vec: [db_a],
        extract_fn=fake_extract,
        embed_fn=lambda *_, **__: _basis_vec(0),
        judge_fn=fake_judge,
    )

    assert seen_overlay_states == [("live", None)]


def test_open_db_supports_generator_and_direct_overrides() -> None:
    from fastapi import FastAPI, Request

    from app.api.cards import get_db
    from app.api.ingest import open_db

    sentinel = object()

    def _make_request(override) -> Request:
        app = FastAPI()
        app.dependency_overrides[get_db] = override
        return Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})

    events: list[str] = []

    def gen_no_arg():
        events.append("enter")
        yield sentinel
        events.append("exit")

    with open_db(_make_request(gen_no_arg)) as conn:
        assert conn is sentinel
    assert events == ["enter", "exit"]

    with open_db(_make_request(lambda: sentinel)) as conn:
        assert conn is sentinel


def test_embed_claims_batches_via_embed_texts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest import workflow

    calls: list[list[str]] = []

    def fake_embed_texts(
        texts: list[str],
        *,
        api_key: str,
        model: str,
        output_dimensionality: int,
        client=None,
    ) -> list[list[float]]:
        calls.append(list(texts))
        return [_basis_vec(idx, dim=output_dimensionality) for idx in range(len(texts))]

    monkeypatch.setattr(workflow, "embed_texts", fake_embed_texts)

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=8,
    )
    vectors = workflow.embed_claims(["first", "second", "third"], settings=settings)

    assert calls == [["first", "second", "third"]]
    assert vectors == [_basis_vec(0, dim=8), _basis_vec(1, dim=8), _basis_vec(2, dim=8)]


def test_build_proposals_judges_independent_components_in_parallel() -> None:
    import threading
    from datetime import datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals
    from app.judge.engine import JudgmentResult

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="issue:1",
            author="@dev",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Topic A.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Topic B.",
        ),
    ]
    barrier = threading.Barrier(2, timeout=2.0)
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    vec_map = {"Claim A": _basis_vec(0), "Claim B": _basis_vec(1)}

    def fake_extract(msgs, *, api_key, model, usage_out=None):
        return [
            CandidateFact("m1", "Claim A", "auth", "@dev", "2026-02-01", "Topic A.", 0, 8, True),
            CandidateFact("m2", "Claim B", "billing", "@dev", "2026-02-02", "Topic B.", 0, 8, True),
        ]

    def fake_judge(
        *,
        claim,
        author,
        date,
        candidates,
        api_key,
        model,
        evidence_quote="",
        message_kind="raw",
        usage_out=None,
    ):
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            barrier.wait()
            if usage_out is not None:
                usage_out["prompt_tokens"] = 10
                usage_out["completion_tokens"] = 5
            return JudgmentResult(judgment="unrelated", target_fact_id=None, reason=claim)
        finally:
            with lock:
                in_flight -= 1

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    usage: dict[str, int] = {}
    proposals = build_proposals(
        None,
        card_id=card_id,
        source_id=source_id,
        source_label="Thread",
        new_messages=messages,
        settings=settings,
        usage_out=usage,
        find_neighbors=lambda _vec: [],
        extract_fn=fake_extract,
        embed_fn=lambda text, **_: vec_map[text],
        judge_fn=fake_judge,
        min_chat_interval_s=0.0,
    )

    assert max_in_flight == 2
    assert [p["claim"] for p in proposals] == ["Claim A", "Claim B"]
    assert usage == {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}


def test_build_proposals_judges_sequentially_when_paced() -> None:
    import threading
    import time
    from datetime import datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals
    from app.judge.engine import JudgmentResult

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="issue:1",
            author="@dev",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Topic A.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Topic B.",
        ),
    ]
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    seen_order: list[str] = []
    vec_map = {"Claim A": _basis_vec(0), "Claim B": _basis_vec(1)}

    def fake_extract(msgs, *, api_key, model):
        return [
            CandidateFact("m1", "Claim A", "auth", "@dev", "2026-02-01", "Topic A.", 0, 8, True),
            CandidateFact("m2", "Claim B", "billing", "@dev", "2026-02-02", "Topic B.", 0, 8, True),
        ]

    def fake_judge(
        *,
        claim,
        author,
        date,
        candidates,
        api_key,
        model,
        evidence_quote="",
        message_kind="raw",
    ):
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            seen_order.append(claim)
        try:
            time.sleep(0.01)
            return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="ok")
        finally:
            with lock:
                in_flight -= 1

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    proposals = build_proposals(
        None,
        card_id=card_id,
        source_id=source_id,
        source_label="Thread",
        new_messages=messages,
        settings=settings,
        find_neighbors=lambda _vec: [],
        extract_fn=fake_extract,
        embed_fn=lambda text, **_: vec_map[text],
        judge_fn=fake_judge,
        min_chat_interval_s=0.01,
    )

    assert max_in_flight == 1
    assert seen_order == ["Claim A", "Claim B"]
    assert [p["claim"] for p in proposals] == ["Claim A", "Claim B"]


def test_build_proposals_keeps_dependent_candidates_chronological() -> None:
    import threading
    import time
    from datetime import datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals
    from app.judge.engine import JudgmentResult

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="issue:1",
            author="@dev",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Use Redis.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Switch to Memcached.",
        ),
    ]
    vec_a = [1.0, 0.0] + [0.0] * 1534
    vec_b = [0.9, 0.43588989] + [0.0] * 1534  # cos sim ~0.90 >= 0.65
    vec_map = {"Use Redis": vec_a, "Switch to Memcached": vec_b}

    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    seen_order: list[str] = []

    def fake_extract(msgs, *, api_key, model):
        # Return reversed order to prove chronological ordering inside the component.
        return [
            CandidateFact("m2", "Switch to Memcached", "cache", "@dev", "2026-02-02", "Switch to Memcached.", 0, 20, True),
            CandidateFact("m1", "Use Redis", "cache", "@dev", "2026-02-01", "Use Redis.", 0, 10, True),
        ]

    def fake_judge(
        *,
        claim,
        author,
        date,
        candidates,
        api_key,
        model,
        evidence_quote="",
        message_kind="raw",
    ):
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            seen_order.append(claim)
        try:
            time.sleep(0.01)
            if candidates:
                return JudgmentResult(judgment="kill", target_fact_id=candidates[0].id, reason="Replaces Redis.")
            return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="First fact.")
        finally:
            with lock:
                in_flight -= 1

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    proposals = build_proposals(
        None,
        card_id=card_id,
        source_id=source_id,
        source_label="Thread",
        new_messages=messages,
        settings=settings,
        find_neighbors=lambda _vec: [],
        extract_fn=fake_extract,
        embed_fn=lambda text, **_: vec_map[text],
        judge_fn=fake_judge,
        min_chat_interval_s=0.0,
    )

    assert max_in_flight == 1
    assert seen_order == ["Use Redis", "Switch to Memcached"]
    assert proposals[0]["judgment"] == "unrelated"
    assert proposals[1]["judgment"] == "kill"
    assert proposals[1]["targetFactId"] == proposals[0]["id"]


def test_build_proposals_passes_evidence_quote_and_derived_message_kind_to_judge() -> None:
    from datetime import datetime, timezone

    from app.extract.client import CandidateFact
    from app.ingest.service import StoredMessage
    from app.ingest.workflow import _embedding_cache, build_proposals

    _embedding_cache.clear()
    card_id = uuid4()
    source_id = str(uuid4())
    messages = [
        StoredMessage(
            id="m1",
            source_id=source_id,
            external_message_id="issue:10",
            author="@maya",
            posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            body="Use Redis for caching.",
        ),
        StoredMessage(
            id="m2",
            source_id=source_id,
            external_message_id="review_comment:20",
            author="@dev",
            posted_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc),
            body="Nit: consider Valkey here.",
        ),
    ]
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payload = json.loads(body["messages"][1]["content"])
        captured_payloads.append(payload)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "conflict",
                                    "target_fact_id": payload["existing_candidates"][0]["id"],
                                    "reason": "Ambiguous scope.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    def fake_extract(msgs, *, api_key, model):
        return [
            CandidateFact("m1", "Use Redis", "cache", "@maya", "2026-02-01", "Use Redis for caching.", 0, 22, True),
            CandidateFact("m2", "Consider Valkey", "cache", "@dev", "2026-02-02", "consider Valkey here", 5, 25, True),
        ]

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        build_proposals(
            None,
            card_id=card_id,
            source_id=source_id,
            source_label="Thread",
            new_messages=messages,
            settings=settings,
            http_client=mock_http,
            find_neighbors=lambda _vec: [],
            extract_fn=fake_extract,
            embed_fn=lambda *_, **__: _basis_vec(0),
        )

    assert len(captured_payloads) == 1
    new_fact = captured_payloads[0]["new_fact"]
    overlay_cand = captured_payloads[0]["existing_candidates"][0]
    assert new_fact["evidence_quote"] == "consider Valkey here"
    assert new_fact["message_kind"] == "review_comment"
    assert overlay_cand["evidence_quote"] == "Use Redis for caching."
    assert overlay_cand["message_kind"] == "issue"


def test_commit_batches_reads_and_validates_card_scope_and_orphan_promotion() -> None:
    from datetime import date, datetime, timezone

    from app.api.ingest import CommitProposal
    from app.ingest.workflow import _embedding_cache, commit_accepted_proposals

    url = _get_database_url()
    _embedding_cache.clear()
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
    )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            old_gid = uuid4()
            fa_id, fb_id = uuid4(), uuid4()
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                    (f"scope-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                    (f"other-{uuid4().hex[:8]}",),
                )
                other_card_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO sources (card_id, kind, title, author, date, url, body) VALUES (%s, 'call_note', 'Note', '@maya', %s, NULL, 'Decision text.') RETURNING id",
                    (card_id, date(2026, 2, 1)),
                )
                src_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO sources (card_id, kind, title, author, date, url, body) VALUES (%s, 'call_note', 'Other', '@maya', %s, NULL, 'Other text.') RETURNING id",
                    (other_card_id, date(2026, 2, 1)),
                )
                other_src_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body) VALUES (%s, 'raw:1', '@maya', %s, 'Keep Redis. Drop Option A.') RETURNING id",
                    (src_id, datetime(2026, 2, 1, tzinfo=timezone.utc)),
                )
                msg_id = cur.fetchone()[0]
                for fid, claim in ((fa_id, "Option A"), (fb_id, "Option B")):
                    cur.execute(
                        """
                        INSERT INTO facts (
                            id, card_id, source_id, source_message_id, claim, lane, author, date,
                            status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                            conflict_group_id
                        )
                        VALUES (%s, %s, %s, %s, %s, 'cache', '@maya', %s,
                                'conflict', 'Keep Redis.', 0, 11, true, %s)
                        """,
                        (fid, card_id, src_id, msg_id, claim, date(2026, 1, 10), old_gid),
                    )

            p0_id = str(uuid4())
            proposals = [
                CommitProposal(
                    id=p0_id,
                    sourceId=str(src_id),
                    sourceMessageId=str(msg_id),
                    claim="Drop Option A",
                    lane="cache",
                    author="@dev",
                    date="2026-02-01",
                    evidenceQuote="Drop Option A.",
                    judgment="kill",
                    targetFactId=str(fa_id),
                    reason="Deprecated A.",
                ),
                CommitProposal(
                    id=str(uuid4()),
                    sourceId=str(src_id),
                    sourceMessageId=str(msg_id),
                    claim="Challenge Option B",
                    lane="cache",
                    author="@dev",
                    date="2026-02-02",
                    evidenceQuote="NOT IN BODY",
                    judgment="conflict",
                    targetFactId=str(fb_id),
                    reason="New clash with promoted B.",
                ),
                CommitProposal(
                    id=str(uuid4()),
                    sourceId=str(src_id),
                    sourceMessageId=str(msg_id),
                    claim="Challenge Drop A",
                    lane="cache",
                    author="@dev",
                    date="2026-02-03",
                    evidenceQuote="Keep Redis.",
                    judgment="conflict",
                    targetFactId=p0_id,
                    reason="In-batch target.",
                ),
            ]
            embeddings = [_basis_vec(0), _basis_vec(1), _basis_vec(2)]

            commit_accepted_proposals(
                conn,
                card_id=card_id,
                proposals=proposals,
                settings=settings,
                precomputed_embeddings=embeddings,
            )

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, claim, status, conflict_group_id, evidence_verified FROM facts WHERE card_id = %s",
                    (card_id,),
                )
                rows = cur.fetchall()
            by_id = {r[0]: r for r in rows}
            by_claim = {r[1]: r for r in rows}
            assert by_id[fa_id][2] == "dead"
            assert by_id[fb_id][2] == "conflict"
            assert by_id[fb_id][3] != old_gid
            assert by_claim["Challenge Option B"][3] == by_id[fb_id][3]
            assert by_claim["Challenge Option B"][4] is False
            assert by_claim["Drop Option A"][2] == "conflict"
            assert by_claim["Challenge Drop A"][3] == by_claim["Drop Option A"][3]

            # Wrong sourceId paired with valid messageId must fail validation.
            bad_source = CommitProposal(
                id=str(uuid4()),
                sourceId=str(other_src_id),
                sourceMessageId=str(msg_id),
                claim="Bad source ref",
                lane="cache",
                author="@dev",
                date="2026-02-04",
                evidenceQuote="Keep Redis.",
                judgment="unrelated",
            )
            with pytest.raises(ValueError, match="does not belong to this source and card"):
                commit_accepted_proposals(
                    conn,
                    card_id=card_id,
                    proposals=[bad_source],
                    settings=settings,
                    precomputed_embeddings=[_basis_vec(3)],
                )
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
