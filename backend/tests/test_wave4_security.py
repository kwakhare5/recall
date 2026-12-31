from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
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
from app.security import (
    ProposalTokenInvalidError,
    ProposalTokenMissingError,
    SlidingWindowRateLimiter,
    build_proposal_token_claims,
    sign_proposal_token,
    verify_proposal_token,
)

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


def _make_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgres://unused",
        "groq_api_key": "groq-test",
        "gemini_api_key": "gemini-test",
        "extraction_model": "extract-model",
        "judgment_model": "judge-model",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_api_key_auth_unset_open_and_enforced() -> None:
    # Unset key leaves reads and writes open.
    open_app = create_app(settings=_make_settings(), db_ping=lambda: None)
    open_client = TestClient(open_app)
    assert open_client.get("/health").status_code == 200

    # Key set, reads open by default, writes require matching header.
    protected_app = create_app(
        settings=_make_settings(recall_api_key="top-secret"),
        db_ping=lambda: None,
    )

    @protected_app.get("/_test_read")
    def _test_read() -> dict[str, bool]:
        return {"ok": True}

    @protected_app.post("/_test_write")
    def _test_write() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(protected_app)
    assert client.get("/health").status_code == 200
    assert client.get("/_test_read").status_code == 200
    assert client.post("/_test_write").status_code == 401
    assert client.post("/_test_write", headers={"X-API-Key": "wrong"}).status_code == 401
    assert (
        client.post("/_test_write", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    assert client.post("/_test_write", headers={"X-API-Key": "top-secret"}).status_code == 200
    assert (
        client.post(
            "/_test_write",
            headers={"Authorization": "Bearer top-secret"},
        ).status_code
        == 200
    )

    # AUTH_REQUIRED_FOR_READS=true gates reads too, while /health stays open.
    strict_app = create_app(
        settings=_make_settings(recall_api_key="top-secret", auth_required_for_reads=True),
        db_ping=lambda: None,
    )

    @strict_app.get("/_test_read")
    def _strict_read() -> dict[str, bool]:
        return {"ok": True}

    strict_client = TestClient(strict_app)
    assert strict_client.get("/health").status_code == 200
    assert strict_client.get("/_test_read").status_code == 401
    assert (
        strict_client.get("/_test_read", headers={"X-API-Key": "top-secret"}).status_code
        == 200
    )


def test_rate_limiter_returns_429_and_retry_after() -> None:
    now = [100.0]
    limiter = SlidingWindowRateLimiter(window_seconds=60.0, clock=lambda: now[0])
    app = create_app(
        settings=_make_settings(
            rate_limit_ingest_per_min=1,
            rate_limit_write_per_min=2,
            rate_limit_read_per_min=2,
        ),
        db_ping=lambda: None,
    )
    app.state.rate_limiter = limiter

    @app.get("/_rl_read")
    def _read() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/_rl_write")
    def _write() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/_rl/ingest")
    def _ingest() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/_rl/ingest/stream")
    def _ingest_stream() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)

    # Ingest bucket: limit 1/min (shared across /ingest and /ingest/stream).
    assert client.post("/_rl/ingest").status_code == 200
    r_ingest = client.post("/_rl/ingest/stream")
    assert r_ingest.status_code == 429
    assert int(r_ingest.headers["retry-after"]) >= 1

    # Write bucket is independent: limit 2/min.
    assert client.post("/_rl_write").status_code == 200
    assert client.post("/_rl_write").status_code == 200
    assert client.post("/_rl_write").status_code == 429

    # Read bucket ignores unverified spoofed API keys so rotation cannot bypass limits.
    assert client.get("/_rl_read", headers={"X-API-Key": "fake-1"}).status_code == 200
    assert client.get("/_rl_read", headers={"X-API-Key": "fake-2"}).status_code == 200
    assert client.get("/_rl_read", headers={"X-API-Key": "fake-3"}).status_code == 429

    # Window expiry allows requests again.
    now[0] += 61.0
    assert client.post("/_rl/ingest").status_code == 200


def test_rate_limiter_proxy_ip_trust_and_bounded_memory() -> None:
    limiter = SlidingWindowRateLimiter(window_seconds=60.0, max_tracked_keys=2)
    assert limiter.allow("read", "ip:a", 10)[0] is True
    assert limiter.allow("read", "ip:b", 10)[0] is True
    assert limiter.allow("read", "ip:c", 10)[0] is True
    assert len(limiter._buckets) == 2

    app = create_app(
        settings=_make_settings(
            recall_api_key="real-proxy-key",
            rate_limit_read_per_min=1,
            trust_proxy_hops=1,
        ),
        db_ping=lambda: None,
    )

    @app.get("/_rl_proxy")
    def _proxy() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)

    # Authenticated proxy separates distinct visitors via X-Recall-Client-IP.
    assert (
        client.get(
            "/_rl_proxy",
            headers={"X-API-Key": "real-proxy-key", "X-Recall-Client-IP": "1.1.1.1"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/_rl_proxy",
            headers={"X-API-Key": "real-proxy-key", "X-Recall-Client-IP": "1.1.1.1"},
        ).status_code
        == 429
    )
    assert (
        client.get(
            "/_rl_proxy",
            headers={"X-API-Key": "real-proxy-key", "X-Recall-Client-IP": "2.2.2.2"},
        ).status_code
        == 200
    )

    # Unauthenticated callers cannot spoof leftmost X-Forwarded-For when trust_proxy_hops=1.
    assert (
        client.get("/_rl_proxy", headers={"X-Forwarded-For": "9.9.9.9, 5.5.5.5"}).status_code
        == 200
    )
    assert (
        client.get("/_rl_proxy", headers={"X-Forwarded-For": "8.8.8.8, 5.5.5.5"}).status_code
        == 429
    )


def test_proposal_token_unit_missing_tampered_and_expired() -> None:
    claims = build_proposal_token_claims(
        card_id="card-1",
        source_id="src-1",
        source_message_id="msg-1",
        judgment="unrelated",
        target_fact_id=None,
        fact_date="2026-01-10",
        author="@maya",
    )
    token = sign_proposal_token(claims, secret="secret-key", ttl_seconds=60, now=1000)

    verify_proposal_token(token, expected_claims=claims, secret="secret-key", now=1059)

    with pytest.raises(ProposalTokenMissingError):
        verify_proposal_token(None, expected_claims=claims, secret="secret-key", now=1010)

    with pytest.raises(ProposalTokenInvalidError):
        verify_proposal_token(token, expected_claims=claims, secret="wrong-secret", now=1010)

    with pytest.raises(ProposalTokenInvalidError):
        verify_proposal_token(token, expected_claims=claims, secret="secret-key", now=1060)

    with pytest.raises(ProposalTokenInvalidError):
        verify_proposal_token(
            token,
            expected_claims={**claims, "judgment": "kill"},
            secret="secret-key",
            now=1010,
        )

    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    with pytest.raises(ProposalTokenInvalidError):
        verify_proposal_token(tampered, expected_claims=claims, secret="secret-key", now=1010)

    # Non-ASCII tampered payload must raise ProposalTokenInvalidError (403), never UnicodeEncodeError (500).
    with pytest.raises(ProposalTokenInvalidError):
        verify_proposal_token("ééé.ààà", expected_claims=claims, secret="secret-key", now=1010)


def test_proposal_token_roundtrip_allows_editable_fields_and_blocks_forgery() -> None:
    url = _get_database_url()

    def handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            req_body = json.loads(request.content.decode("utf-8"))
            count = len(req_body["requests"])
            return httpx.Response(
                200,
                json={"embeddings": [{"values": _basis_vec(0)} for _ in range(count)]},
            )
        body = json.loads(request.content.decode("utf-8"))
        user_payload = json.loads(body["messages"][1]["content"])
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
                                            "claim": "Use Redis for sessions",
                                            "lane": "auth",
                                            "author": "@maya",
                                            "date": "2026-01-10",
                                            "evidence_quote": "We will use Redis for sessions.",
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
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'token test') RETURNING id",
                    (f"tok-{uuid4().hex[:8]}",),
                )
                card_id = str(cur.fetchone()[0])

            settings = _make_settings(
                proposal_signing_secret="hmac-secret-test",
                proposal_token_ttl_seconds=3600,
                rate_limit_ingest_per_min=20,
                rate_limit_write_per_min=20,
            )
            app = create_app(settings=settings, db_ping=lambda: None)
            mock_http = httpx.Client(transport=httpx.MockTransport(handler))

            def _override_db() -> Iterator[psycopg.Connection]:
                yield conn

            def _override_http() -> httpx.Client:
                return mock_http

            app.dependency_overrides[get_db] = _override_db
            app.dependency_overrides[get_http_client] = _override_http
            client = TestClient(app)

            ingest_resp = client.post(
                f"/cards/{card_id}/ingest",
                json={
                    "rawText": "We will use Redis for sessions. Keep TTL at 7 days.",
                    "author": "@maya",
                    "date": "2026-01-10",
                },
            )
            assert ingest_resp.status_code == 200
            proposal = ingest_resp.json()["proposals"][0]
            assert proposal.get("proposalToken")

            # Missing token -> 400.
            without_token = {k: v for k, v in proposal.items() if k != "proposalToken"}
            assert (
                client.post(f"/cards/{card_id}/commit", json={"proposals": [without_token]}).status_code
                == 400
            )

            # Tampered immutable field (judgment) -> 403.
            forged_judgment = {**proposal, "judgment": "kill", "targetFactId": str(uuid4())}
            assert (
                client.post(f"/cards/{card_id}/commit", json={"proposals": [forged_judgment]}).status_code
                == 403
            )

            # Expired token -> 403.
            expired_token = sign_proposal_token(
                build_proposal_token_claims(
                    card_id=card_id,
                    source_id=proposal["sourceId"],
                    source_message_id=proposal["sourceMessageId"],
                    judgment=proposal["judgment"],
                    target_fact_id=proposal.get("targetFactId"),
                    fact_date=proposal["date"],
                    author=proposal["author"],
                ),
                secret="hmac-secret-test",
                ttl_seconds=1,
                now=time.time() - 10,
            )
            assert (
                client.post(
                    f"/cards/{card_id}/commit",
                    json={"proposals": [{**proposal, "proposalToken": expired_token}]},
                ).status_code
                == 403
            )

            # Editing claim, lane, evidenceQuote, keepBoth stays allowed -> 200.
            edited = {
                **proposal,
                "claim": "Use Redis for user sessions",
                "lane": "sessions",
                "evidenceQuote": "Keep TTL at 7 days.",
                "keepBoth": True,
                "accepted": True,
            }
            commit_resp = client.post(
                f"/cards/{card_id}/commit",
                json={"proposals": [edited]},
            )
            assert commit_resp.status_code == 200
            committed_claims = [f["claim"] for f in commit_resp.json()["facts"]]
            assert "Use Redis for user sessions" in committed_claims
            mock_http.close()
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
