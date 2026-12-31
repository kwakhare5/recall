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


class _FakeDB:
    """In-memory fake Postgres DB tracking open checkouts and basic card/source/fact tables."""

    def __init__(self, card_id) -> None:
        from datetime import datetime, timezone

        self.card_id = card_id
        self.cards = {card_id: {"id": card_id, "name": "test-card", "subtitle": "", "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}}
        self.sources: dict = {}
        self.messages: dict = {}
        self.facts: dict = {}
        self.open_checkouts = 0
        self.commit_count = 0
        self.executed_sql: list[str] = []

    def conn_ctx(self):
        db = self

        def _gen():
            db.open_checkouts += 1
            try:
                yield _FakeConn(db)
            finally:
                db.open_checkouts -= 1

        return _gen()


class _FakeConn:
    def __init__(self, db: _FakeDB) -> None:
        self._db = db

    def cursor(self):
        return _FakeCursor(self._db)

    def commit(self) -> None:
        self._db.commit_count += 1


class _FakeCursor:
    def __init__(self, db: _FakeDB) -> None:
        self._db = db
        self._rows: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def execute(self, sql: str, params=()) -> None:
        from datetime import datetime, timezone

        norm = " ".join(sql.split())
        self._db.executed_sql.append(norm)
        self._rows = []
        self.rowcount = 0

        if norm.startswith("SELECT extversion FROM pg_extension"):
            self._rows = [("0.8.0",)]
            return

        if norm.startswith("SET LOCAL "):
            return

        if norm.startswith("SELECT pg_advisory_xact_lock"):
            return

        if norm.startswith("SELECT source_message_id, LOWER(TRIM(claim)) FROM facts"):
            cid, mids = params
            mid_set = set(mids)
            self._rows = [
                (f["source_message_id"], f["claim"].strip().lower())
                for f in self._db.facts.values()
                if str(f["card_id"]) == str(cid) and f["source_message_id"] in mid_set
            ]
            return

        if norm.startswith("SELECT c.id, c.name, c.subtitle, c.created_at, s.id, s.card_id, s.kind"):
            c = self._db.cards.get(params[0])
            if c is None:
                return
            srcs = sorted(
                (s for s in self._db.sources.values() if str(s["card_id"]) == str(params[0])),
                key=lambda s: s["date"],
                reverse=True,
            )
            if not srcs:
                self._rows = [(c["id"], c["name"], c["subtitle"], c["created_at"], None, None, None, None, None, None, None, None)]
                return
            self._rows = [
                (
                    c["id"], c["name"], c["subtitle"], c["created_at"],
                    s["id"], s["card_id"], s["kind"], s["title"], s["author"], s["date"], s["url"], s["body"],
                )
                for s in srcs
            ]
            return

        if norm.startswith("SELECT 1 FROM cards WHERE id = %s"):
            if params[0] in self._db.cards:
                self._rows = [(1,)]
            return

        if "FROM cards c" in norm and "WHERE c.id = %s" in norm:
            c = self._db.cards.get(params[0])
            if c is not None:
                self._rows = [(c["id"], c["name"], c["subtitle"], c["created_at"], None, None, None, None, None, None, None)]
            return

        if norm.startswith("SELECT id, title FROM sources WHERE card_id = %s AND url = %s"):
            for s in self._db.sources.values():
                if str(s["card_id"]) == str(params[0]) and s["url"] == params[1]:
                    self._rows = [(s["id"], s["title"])]
                    return
            return

        if norm.startswith("SELECT id FROM sources WHERE card_id = %s AND url = %s"):
            for s in self._db.sources.values():
                if str(s["card_id"]) == str(params[0]) and s["url"] == params[1]:
                    self._rows = [(s["id"],)]
                    return
            return

        if norm.startswith("SELECT external_message_id FROM source_messages WHERE source_id = %s"):
            self._rows = [
                (m["external_message_id"],)
                for m in self._db.messages.values()
                if m["source_id"] == params[0]
            ]
            return

        if norm.startswith("INSERT INTO sources"):
            card_id, kind, title, author, src_date = params[0], params[1], params[2], params[3], params[4]
            if "NULL" in norm:
                src_url, body = None, params[5]
            else:
                src_url, body = params[5], params[6]
                for s in self._db.sources.values():
                    if str(s["card_id"]) == str(card_id) and s["url"] == src_url:
                        return
            sid = uuid4()
            self._db.sources[sid] = {
                "id": sid,
                "card_id": card_id,
                "kind": kind,
                "title": title,
                "author": author,
                "date": src_date,
                "url": src_url,
                "body": body,
            }
            self._rows = [(sid,)]
            return

        if norm.startswith("INSERT INTO source_messages"):
            if "UNNEST(" in norm:
                sid, ext_ids, authors, posted_ats, bodies = params
                rows: list[tuple[Any, Any]] = []
                for ext_id, author, posted_at, body in zip(
                    ext_ids, authors, posted_ats, bodies, strict=True
                ):
                    exists = any(
                        str(m["source_id"]) == str(sid) and m["external_message_id"] == ext_id
                        for m in self._db.messages.values()
                    )
                    if exists:
                        continue
                    mid = uuid4()
                    self._db.messages[mid] = {
                        "id": mid,
                        "source_id": sid,
                        "external_message_id": ext_id,
                        "author": author,
                        "posted_at": posted_at,
                        "body": body,
                    }
                    rows.append((mid, ext_id))
                self._rows = rows
                return
            sid, ext_id, author, posted_at, body = params
            for m in self._db.messages.values():
                if str(m["source_id"]) == str(sid) and m["external_message_id"] == ext_id:
                    return
            mid = uuid4()
            self._db.messages[mid] = {
                "id": mid,
                "source_id": sid,
                "external_message_id": ext_id,
                "author": author,
                "posted_at": posted_at,
                "body": body,
            }
            self._rows = [(mid,)]
            return

        if norm.startswith(
            "SELECT id, external_message_id FROM source_messages WHERE source_id = %s AND external_message_id = ANY(%s)"
        ):
            sid, ext_ids = params
            ext_set = set(ext_ids)
            self._rows = [
                (m["id"], m["external_message_id"])
                for m in self._db.messages.values()
                if str(m["source_id"]) == str(sid) and m["external_message_id"] in ext_set
            ]
            return

        if norm.startswith("SELECT id FROM source_messages WHERE source_id = %s AND external_message_id = %s"):
            for m in self._db.messages.values():
                if str(m["source_id"]) == str(params[0]) and m["external_message_id"] == params[1]:
                    self._rows = [(m["id"],)]
                    return
            return

        if norm.startswith("SELECT sm.source_id, sm.id, sm.body FROM source_messages sm JOIN sources s"):
            mids, cid = params
            mid_set = set(mids)
            for mid in mid_set:
                m = self._db.messages.get(mid)
                if m is None:
                    continue
                s = next(
                    (src for src in self._db.sources.values() if str(src["id"]) == str(m["source_id"])),
                    None,
                )
                if s and str(s["card_id"]) == str(cid):
                    self._rows.append((s["id"], m["id"], m["body"]))
            return

        if "CROSS JOIN LATERAL" in norm or "WITH q AS (SELECT %s::vector AS emb)" in norm or "1 - (embedding <=> %s::vector) AS similarity" in norm:
            # Return no pre-existing DB rows in these focused unit tests.
            return

        if norm.startswith("SELECT id, conflict_group_id FROM facts WHERE conflict_group_id = ANY(%s) AND status <> 'dead'"):
            gids = set(params[0])
            self._rows = [
                (f["id"], f["conflict_group_id"])
                for f in self._db.facts.values()
                if f["conflict_group_id"] in gids and f["status"] != "dead"
            ]
            return

        if norm.startswith("SELECT id, conflict_group_id, status FROM facts WHERE id = ANY(%s) AND card_id = %s"):
            fids, cid = params
            for fid in set(fids):
                f = self._db.facts.get(fid)
                if f and str(f["card_id"]) == str(cid):
                    self._rows.append((f["id"], f["conflict_group_id"], f["status"]))
            return

        if norm.startswith("INSERT INTO facts"):
            if "UNNEST(" in norm:
                (
                    card_id, ids, source_ids, msg_ids, claims, lanes, authors, dates,
                    statuses, quotes, starts, ends, verifieds, replaces_ids, group_ids,
                    _embeddings,
                ) = params
                for row in zip(
                    ids, source_ids, msg_ids, claims, lanes, authors, dates,
                    statuses, quotes, starts, ends, verifieds, replaces_ids, group_ids,
                    strict=True,
                ):
                    fid = row[0]
                    self._db.facts[fid] = {
                        "id": fid,
                        "card_id": card_id,
                        "source_id": row[1],
                        "source_message_id": row[2],
                        "claim": row[3],
                        "lane": row[4],
                        "author": row[5],
                        "date": row[6],
                        "status": row[7],
                        "evidence_quote": row[8],
                        "evidence_start": row[9],
                        "evidence_end": row[10],
                        "evidence_verified": row[11],
                        "replaces_fact_id": row[12],
                        "conflict_group_id": row[13],
                        "killed_by_fact_id": None,
                        "killed_at": None,
                        "killed_reason": None,
                        "killed_on_date": None,
                        "resolved_by": None,
                    }
                self.rowcount = len(ids)
                return
            fid = uuid4()
            self._db.facts[fid] = {
                "id": fid,
                "card_id": params[0],
                "source_id": params[1],
                "source_message_id": params[2],
                "claim": params[3],
                "lane": params[4],
                "author": params[5],
                "date": params[6],
                "status": params[7],
                "evidence_quote": params[8],
                "evidence_start": params[9],
                "evidence_end": params[10],
                "evidence_verified": params[11],
                "replaces_fact_id": params[12],
                "conflict_group_id": params[13],
                "killed_by_fact_id": None,
                "killed_at": None,
                "killed_reason": None,
                "killed_on_date": None,
                "resolved_by": None,
            }
            self._rows = [(fid,)]
            return

        if norm.startswith("UPDATE facts SET status = 'dead'"):
            killer_id, reason, killed_on_date, target_id = params
            f = self._db.facts[target_id]
            if f["status"] not in ("live", "conflict"):
                self.rowcount = 0
                return
            f["status"] = "dead"
            f["conflict_group_id"] = None
            f["killed_by_fact_id"] = killer_id
            f["killed_at"] = datetime.now(timezone.utc)
            f["killed_reason"] = reason
            f["killed_on_date"] = killed_on_date
            f["resolved_by"] = "ai"
            self.rowcount = 1
            return

        if norm.startswith("SELECT id FROM facts WHERE conflict_group_id = %s AND status <> 'dead'"):
            gid = params[0]
            self._rows = [
                (f["id"],)
                for f in self._db.facts.values()
                if f["conflict_group_id"] == gid and f["status"] != "dead"
            ]
            return

        if norm.startswith("UPDATE facts SET status = 'live', conflict_group_id = NULL WHERE id = %s"):
            f = self._db.facts[params[0]]
            f["status"] = "live"
            f["conflict_group_id"] = None
            return

        if norm.startswith("UPDATE facts SET status = 'conflict', conflict_group_id = %s WHERE id = %s"):
            gid, target_id = params
            f = self._db.facts[target_id]
            if f["status"] not in ("live", "conflict"):
                self.rowcount = 0
                return
            f["status"] = "conflict"
            f["conflict_group_id"] = gid
            self.rowcount = 1
            return

        if norm.startswith("SELECT id, card_id, kind, title, author, date, url, body FROM sources"):
            self._rows = [
                (s["id"], s["card_id"], s["kind"], s["title"], s["author"], s["date"], s["url"], s["body"])
                for s in self._db.sources.values()
                if s["card_id"] == params[0]
            ]
            return

        if "FROM facts f LEFT JOIN source_messages sm" in norm and "WHERE f.card_id = %s" in norm:
            for f in self._db.facts.values():
                if f["card_id"] != params[0]:
                    continue
                m = self._db.messages.get(f["source_message_id"])
                self._rows.append(
                    (
                        f["id"], f["card_id"], f["source_id"], f["claim"], f["lane"], f["author"],
                        f["date"], f["status"], f["evidence_quote"], f["evidence_verified"],
                        f["replaces_fact_id"], f["killed_by_fact_id"], f["killed_at"],
                        f["resolved_by"], f["conflict_group_id"], f["killed_reason"], f["killed_on_date"],
                        f["evidence_start"], f["evidence_end"],
                        m["body"] if m else None,
                        m["author"] if m else None,
                        m["posted_at"] if m else None,
                        m["external_message_id"] if m else None,
                    )
                )
            return

        if "killed_reason, killed_on_date FROM facts WHERE card_id = %s" in norm:
            self._rows = [
                (
                    f["id"], f["card_id"], f["source_id"], f["claim"], f["lane"], f["author"],
                    f["date"], f["status"], f["evidence_quote"], f["evidence_verified"],
                    f["replaces_fact_id"], f["killed_by_fact_id"], f["killed_at"],
                    f["resolved_by"], f["conflict_group_id"], f["killed_reason"], f["killed_on_date"],
                )
                for f in self._db.facts.values()
                if f["card_id"] == params[0]
            ]
            return

        raise AssertionError(f"Unhandled SQL in fake DB: {norm}")


def _make_fake_client(
    db: _FakeDB,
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
    app.dependency_overrides[get_db] = db.conn_ctx
    app.dependency_overrides[get_http_client] = lambda: mock_http
    return TestClient(app), mock_http


def test_failed_ingest_does_not_persist_messages_and_releases_db_during_http() -> None:
    from app.ingest.workflow import _embedding_cache

    _embedding_cache.clear()
    card_id = uuid4()
    db = _FakeDB(card_id)
    extract_attempt = {"n": 0}
    checkouts_during_http: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        checkouts_during_http.append(db.open_checkouts)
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
                                            "author": "@maya",
                                            "date": "2026-02-01",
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

    client, mock_http = _make_fake_client(db, handler)
    try:
        first = client.post(
            f"/cards/{card_id}/ingest",
            json={"githubUrl": "https://github.com/acme/repo/issues/500"},
        )
        assert first.status_code == 502
        assert db.sources == {}
        assert db.messages == {}
        assert all(c == 0 for c in checkouts_during_http)

        retry = client.post(
            f"/cards/{card_id}/ingest",
            json={"githubUrl": "https://github.com/acme/repo/issues/500"},
        )
        assert retry.status_code == 200
        proposals = retry.json()["proposals"]
        assert len(proposals) == 1
        assert len(db.sources) == 1
        assert len(db.messages) == 1
        actual_src_id = str(next(iter(db.sources)))
        actual_msg_id = str(next(iter(db.messages)))
        assert proposals[0]["sourceId"] == actual_src_id
        assert proposals[0]["sourceMessageId"] == actual_msg_id
        assert all(c == 0 for c in checkouts_during_http)
    finally:
        mock_http.close()


def test_same_batch_proposals_are_judged_and_committed_against_each_other() -> None:
    from datetime import date

    from app.ingest.workflow import _embedding_cache

    _embedding_cache.clear()
    card_id = uuid4()
    db = _FakeDB(card_id)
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
                                                "author": "@dev",
                                                "date": "2026-02-02",
                                                "evidence_quote": "Actually switch cache to Memcached.",
                                            },
                                            {
                                                "source_message_id": msgs[0]["source_message_id"],
                                                "claim": "Use Redis for cache",
                                                "lane": "cache",
                                                "author": "@maya",
                                                "date": "2026-02-01",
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

    client, mock_http = _make_fake_client(db, handler)
    try:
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


def test_orphan_conflict_promotion_and_embedding_cache_reuse() -> None:
    from datetime import date

    from app.ingest.workflow import _embedding_cache

    _embedding_cache.clear()
    card_id = uuid4()
    db = _FakeDB(card_id)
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
                                            "author": "@maya",
                                            "date": "2026-02-01",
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

    client, mock_http = _make_fake_client(db, handler)
    try:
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
        src_id = next(iter(db.sources))
        msg_id = next(iter(db.messages))
        fa_id, fb_id = uuid4(), uuid4()
        for fid, claim in ((fa_id, "Option A"), (fb_id, "Option B")):
            db.facts[fid] = {
                "id": fid,
                "card_id": card_id,
                "source_id": src_id,
                "source_message_id": msg_id,
                "claim": claim,
                "lane": "cache",
                "author": "@maya",
                "date": date(2026, 1, 10),
                "status": "conflict",
                "evidence_quote": "Use Redis for cache.",
                "evidence_start": 0,
                "evidence_end": 20,
                "evidence_verified": True,
                "replaces_fact_id": None,
                "conflict_group_id": gid,
                "killed_by_fact_id": None,
                "killed_at": None,
                "killed_reason": None,
                "killed_on_date": None,
                "resolved_by": None,
            }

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
        assert db.facts[fa_id]["status"] == "dead"
        assert db.facts[fa_id]["conflict_group_id"] is None
        assert db.facts[fa_id]["killed_reason"] == "Option A was deprecated."
        assert db.facts[fa_id]["killed_on_date"] == date(2026, 2, 10)
        assert db.facts[fb_id]["status"] == "live"
        assert db.facts[fb_id]["conflict_group_id"] is None
    finally:
        mock_http.close()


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

    _embedding_cache.clear()
    card_id = uuid4()
    db = _FakeDB(card_id)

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
                                            "author": "@maya",
                                            "date": "2026-02-01",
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

    client, mock_http = _make_fake_client(db, handler)
    try:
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
        for row in db.facts.values():
            assert row["replaces_fact_id"] is None
            assert row["conflict_group_id"] is None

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

    _embedding_cache.clear()
    card_id = uuid4()
    other_card_id = uuid4()
    db = _FakeDB(card_id)
    src_id = uuid4()
    other_src_id = uuid4()
    msg_id = uuid4()
    db.sources[src_id] = {
        "id": src_id,
        "card_id": card_id,
        "kind": "call_note",
        "title": "Note",
        "author": "@maya",
        "date": date(2026, 2, 1),
        "url": None,
        "body": "Decision text.",
    }
    db.sources[other_src_id] = {
        "id": other_src_id,
        "card_id": other_card_id,
        "kind": "call_note",
        "title": "Other",
        "author": "@maya",
        "date": date(2026, 2, 1),
        "url": None,
        "body": "Other text.",
    }
    db.messages[msg_id] = {
        "id": msg_id,
        "source_id": src_id,
        "external_message_id": "raw:1",
        "author": "@maya",
        "posted_at": datetime(2026, 2, 1, tzinfo=timezone.utc),
        "body": "Keep Redis. Drop Option A.",
    }

    old_gid = uuid4()
    fa_id, fb_id = uuid4(), uuid4()
    for fid, claim in ((fa_id, "Option A"), (fb_id, "Option B")):
        db.facts[fid] = {
            "id": fid,
            "card_id": card_id,
            "source_id": src_id,
            "source_message_id": msg_id,
            "claim": claim,
            "lane": "cache",
            "author": "@maya",
            "date": date(2026, 1, 10),
            "status": "conflict",
            "evidence_quote": "Keep Redis.",
            "evidence_start": 0,
            "evidence_end": 11,
            "evidence_verified": True,
            "replaces_fact_id": None,
            "conflict_group_id": old_gid,
            "killed_by_fact_id": None,
            "killed_at": None,
            "killed_reason": None,
            "killed_on_date": None,
            "resolved_by": None,
        }

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=1536,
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
        _FakeConn(db),
        card_id=card_id,
        proposals=proposals,
        settings=settings,
        precomputed_embeddings=embeddings,
    )

    msg_queries = [q for q in db.executed_sql if "FROM source_messages sm JOIN sources s" in q]
    target_queries = [q for q in db.executed_sql if "SELECT id, conflict_group_id, status FROM facts WHERE id = ANY(%s)" in q]
    assert len(msg_queries) == 1
    assert len(target_queries) == 1

    facts_by_claim = {f["claim"]: f for f in db.facts.values()}
    assert db.facts[fa_id]["status"] == "dead"
    assert db.facts[fb_id]["status"] == "conflict"
    assert db.facts[fb_id]["conflict_group_id"] != old_gid
    assert facts_by_claim["Challenge Option B"]["conflict_group_id"] == db.facts[fb_id]["conflict_group_id"]
    assert facts_by_claim["Challenge Option B"]["evidence_verified"] is False
    assert facts_by_claim["Drop Option A"]["status"] == "conflict"
    assert facts_by_claim["Challenge Drop A"]["conflict_group_id"] == facts_by_claim["Drop Option A"]["conflict_group_id"]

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
            _FakeConn(db),
            card_id=card_id,
            proposals=[bad_source],
            settings=settings,
            precomputed_embeddings=[_basis_vec(3)],
        )
