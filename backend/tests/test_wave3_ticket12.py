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

from app.api import get_db
from app.api.ingest import CommitProposal
from app.config import Settings, load_settings
from app.db import DEFAULT_MIGRATIONS_DIR, connect
from app.ingest.commit import commit_accepted_proposals
from app.ingest.github import GitHubThread, IngestedMessage
from app.ingest.service import StoredMessage, persist_prepared_ingest, prepare_github_ingest
from app.ingest.workflow import _embedding_cache, build_proposals
from app.judge.engine import (
    BATCH_SYSTEM_PROMPT,
    FRONTIER_SYSTEM_PROMPT,
    JudgmentResult,
    _finalize_judgment,
    judge_fact,
    should_escalate_to_frontier,
)
from app.judge.lookup import (
    NeighborFact,
    _build_or_tsquery,
    find_candidate_facts,
    find_candidate_facts_batch,
    load_sibling_conflict_claims,
    rrf_fuse,
)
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


def _neighbor(
    fact_id: str,
    claim: str,
    *,
    lane: str = "auth",
    sim: float = 0.8,
    group_id: str | None = None,
) -> NeighborFact:
    return NeighborFact(
        id=fact_id,
        claim=claim,
        lane=lane,
        author="@dev",
        date=date(2026, 1, 10),
        status="conflict" if group_id else "live",
        evidence_quote=claim,
        conflict_group_id=group_id,
        similarity=sim,
        author_association="MEMBER",
        review_state="APPROVED",
        pr_merged=True,
        replaces_fact_id="old-1",
        evidence_verified=False,
        sibling_conflict_claims=("Other option",),
    )


def test_rrf_fuse_combines_ranks_and_soft_boosts_lane_without_hard_filter() -> None:
    a = _neighbor("a", "Use JWT", lane="auth", sim=0.9)
    b = _neighbor("b", "Use X_FLAG", lane="deploy", sim=0.7)
    c = _neighbor("c", "Use cookies", lane="auth", sim=0.75)

    fused = rrf_fuse([a, c], [b, c], k=60, query_lane="auth", lane_boost=0.005, top_k=3)
    # c appears in both arms + lane boost -> #1; b (different lane) is still included (no hard filter)
    assert [f.id for f in fused] == ["c", "a", "b"]


def test_judge_context_serialization_and_should_escalate_to_frontier() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "kill",
                                    "target_fact_id": "n-1",
                                    "reason": "Replaces old rule.",
                                    "confidence": 0.92,
                                }
                            )
                        }
                    }
                ]
            },
        )

    cand = _neighbor("n-1", "Old auth rule", lane="auth", sim=0.91)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = judge_fact(
            claim="New auth rule",
            author="@lead",
            date="2026-02-01",
            candidates=[cand],
            api_key="k",
            model="m",
            lane="auth",
            evidence_quote="Use new auth rule.",
            evidence_verified=False,
            author_association="OWNER",
            review_state="APPROVED",
            pr_merged=True,
            request_confidence=True,
            client=client,
        )

    payload = json.loads(captured["messages"][1]["content"])
    nf = payload["new_fact"]
    ec = payload["existing_candidates"][0]
    assert nf["lane"] == "auth"
    assert nf["evidence_verified"] is False
    assert nf["author_association"] == "OWNER"
    assert nf["review_state"] == "APPROVED"
    assert nf["pr_merged"] is True
    assert ec["author_association"] == "MEMBER"
    assert ec["review_state"] == "APPROVED"
    assert ec["pr_merged"] is True
    assert ec["replaces_fact_id"] == "old-1"
    assert ec["sibling_conflict_claims"] == ["Other option"]
    assert res.confidence == pytest.approx(0.92)

    assert should_escalate_to_frontier(JudgmentResult("kill", "n-1", "r"), [cand]) is True
    assert should_escalate_to_frontier(JudgmentResult("confirm", "n-1", "r"), [cand], evidence_verified=False) is True
    assert should_escalate_to_frontier(
        JudgmentResult("confirm", "n-1", "r"),
        [_neighbor("n-1", "x", sim=0.75)],
    ) is True
    assert should_escalate_to_frontier(JudgmentResult("confirm", "n-1", "r"), [cand]) is False


def test_load_settings_ticket_12_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "e")
    monkeypatch.setenv("EXTRACTION_MODEL", "m")
    monkeypatch.setenv("ENABLE_HYBRID_RRF", "true")
    monkeypatch.setenv("RRF_LANE_BOOST", "0.01")
    monkeypatch.setenv("FRONTIER_MODEL", "frontier-x")

    s = load_settings(env_file=None)
    assert s.enable_hybrid_rrf is True
    assert s.rrf_lane_boost == pytest.approx(0.01)
    assert s.frontier_model == "frontier-x"


def test_prompt_consistency_and_non_finite_confidence() -> None:
    for field in (
        "evidence_quote",
        "evidence_verified",
        "lane",
        "message_kind",
        "author_association",
        "review_state",
        "pr_merged",
        "replaces_fact_id",
        "sibling_conflict_claims",
    ):
        assert field in BATCH_SYSTEM_PROMPT
    assert '"confidence": 0.0' in FRONTIER_SYSTEM_PROMPT

    res_nan = _finalize_judgment(
        judgment="confirm",
        target_fact_id="n-1",
        reason="ok",
        candidate_ids={"n-1"},
        confidence=float("nan"),
    )
    res_inf = _finalize_judgment(
        judgment="confirm",
        target_fact_id="n-1",
        reason="ok",
        candidate_ids={"n-1"},
        confidence=float("inf"),
    )
    assert res_nan.confidence is None
    assert res_inf.confidence is None
    assert _build_or_tsquery("Switch default cache TTL from 60s to 300s!!") == (
        "switch | default | cache | ttl | from | 60s | to | 300s"
    )


def test_zero_new_comment_pr_reimport_refreshes_pr_metadata() -> None:
    url = _get_database_url()
    pr_url = f"https://github.com/acme/repo/pull/{uuid4().int % 900000 + 1000}"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/comments") or path.endswith("/reviews"):
            return httpx.Response(200, json=[])
        if "/pulls/" in path:
            return httpx.Response(
                200,
                json={
                    "merged": True,
                    "draft": False,
                    "merged_by": {"login": "lead"},
                    "closed_at": "2026-02-05T10:00:00Z",
                },
            )
        return httpx.Response(
            200,
            headers={"ETag": '"etag-updated"'},
            json={
                "id": 991,
                "title": "PR metadata refresh",
                "body": "Keep Redis.",
                "user": {"login": "maya"},
                "created_at": "2026-02-01T10:00:00Z",
            },
        )

    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="judge",
    )
    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                    (f"pr-refresh-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO sources (card_id, kind, title, author, date, url, body, pr_merged, external_etag)
                    VALUES (%s, 'github_pr', 'PR metadata refresh', '@maya', %s, %s, 'Keep Redis.', false, '"etag-old"')
                    RETURNING id
                    """,
                    (card_id, date(2026, 2, 1), pr_url),
                )
                src_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO source_messages (source_id, external_message_id, author, posted_at, body)
                    VALUES (%s, 'issue:991', '@maya', %s, 'Keep Redis.')
                    """,
                    (src_id, datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)),
                )

            app = create_app(settings=settings, db_ping=lambda: None)
            mock_http = httpx.Client(transport=httpx.MockTransport(handler))

            def _override_db() -> Iterator[psycopg.Connection]:
                yield conn

            from app.api import get_http_client

            app.dependency_overrides[get_db] = _override_db
            app.dependency_overrides[get_http_client] = lambda: mock_http
            try:
                client = TestClient(app)
                resp = client.post(f"/cards/{card_id}/ingest", json={"githubUrl": pr_url})
                assert resp.status_code == 200
                assert resp.json()["proposals"] == []
                assert resp.json()["reusedSource"] is True
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT pr_merged, merged_by, external_etag FROM sources WHERE id = %s",
                        (src_id,),
                    )
                    assert cur.fetchone() == (True, "@lead", '"etag-updated"')
            finally:
                mock_http.close()
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()


def test_frontier_escalation_opt_in_via_build_proposals() -> None:
    _embedding_cache.clear()
    models_called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        models_called.append(body["model"])
        if body["model"] == "frontier-judge":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "judgment": "conflict",
                                        "target_fact_id": "db-1",
                                        "reason": "Frontier downgraded kill to conflict.",
                                        "confidence": 0.78,
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "kill",
                                    "target_fact_id": "db-1",
                                    "reason": "Base model proposed kill.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    msg = StoredMessage(
        id="m1",
        source_id="s1",
        external_message_id="review:1",
        author="@lead",
        posted_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
        body="Maybe switch cache.",
        author_association="OWNER",
        review_state="APPROVED",
    )
    settings_off = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="base-judge",
        frontier_model=None,
    )
    settings_on = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="base-judge",
        frontier_model="frontier-judge",
    )
    from app.extract.client import CandidateFact

    fake_extract = lambda _msgs, **_: [  # noqa: E731
        CandidateFact("m1", "Switch cache", "cache", "@lead", "2026-02-01", "Maybe switch cache.", 0, 19, True)
    ]
    neighbor = _neighbor("db-1", "Use Redis", lane="cache", sim=0.92)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        out_off = build_proposals(
            None,
            card_id=uuid4(),
            source_id="s1",
            source_label="PR #1",
            new_messages=[msg],
            settings=settings_off,
            http_client=client,
            find_neighbors=lambda _v: [neighbor],
            extract_fn=fake_extract,
            embed_fn=lambda *_, **__: _basis_vec(0),
            source_pr_merged=True,
        )
        out_on = build_proposals(
            None,
            card_id=uuid4(),
            source_id="s1",
            source_label="PR #1",
            new_messages=[msg],
            settings=settings_on,
            http_client=client,
            find_neighbors=lambda _v: [neighbor],
            extract_fn=fake_extract,
            embed_fn=lambda *_, **__: _basis_vec(0),
            source_pr_merged=True,
        )

    assert out_off[0]["judgment"] == "kill"
    assert "confidence" not in out_off[0]
    assert out_on[0]["judgment"] == "conflict"
    assert out_on[0]["confidence"] == pytest.approx(0.78)
    assert models_called == ["base-judge", "base-judge", "frontier-judge"]


def test_ticket_12_v3_neon_rrf_adr0006_confirm_provenance_audit_and_human_resolve() -> None:
    """Applies migration 0003 inside a rolled-back Neon transaction; leaves live Neon untouched."""
    url = _get_database_url()
    sql_0003 = (DEFAULT_MIGRATIONS_DIR / "0003_accuracy_and_cache.sql").read_text(encoding="utf-8")
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="judge",
        embedding_model="gemini-embedding-001",
        embedding_dim=1536,
        enable_hybrid_rrf=True,
    )
    settings_other_model = Settings(
        database_url="postgres://unused",
        groq_api_key="g",
        gemini_api_key="e",
        extraction_model="ext",
        judgment_model="judge",
        embedding_model="other-embed-model",
        embedding_dim=1536,
    )

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(sql_0003)
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 't12') RETURNING id",
                    (f"t12-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]

            thread = GitHubThread(
                kind="github_pr",
                url=f"https://github.com/acme/repo/pull/{uuid4().hex[:6]}",
                title="Retry flag PR",
                author="@maya",
                date=date(2026, 2, 1),
                body="Keep X_RETRY_POLICY_V2 enabled.",
                etag='"etag-t12"',
                pr_merged=True,
                pr_draft=False,
                merged_by="@lead",
                closed_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
                messages=[
                    IngestedMessage(
                        external_message_id="review:1",
                        author="@lead",
                        posted_at=datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc),
                        body="Keep X_RETRY_POLICY_V2 enabled. Confirm retry policy.",
                        path="src/retry.py",
                        diff_hunk="@@ -1,1 +1,1 @@\n+X_RETRY_POLICY_V2 = True",
                        html_url="https://github.com/acme/repo/pull/1#pullrequestreview-1",
                        author_association="OWNER",
                        review_state="APPROVED",
                        content_hash="hash-1",
                    )
                ],
            )
            prepared = prepare_github_ingest(
                thread,
                existing_source_id=None,
                existing_title=None,
                seen_external_ids=set(),
            )
            src_id, msg_map = persist_prepared_ingest(conn, card_id=str(card_id), prepared=prepared)
            msg_id = msg_map["review:1"]

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT external_etag, pr_merged, merged_by FROM sources WHERE id = %s",
                    (src_id,),
                )
                assert cur.fetchone() == ('"etag-t12"', True, "@lead")
                cur.execute(
                    "SELECT author_association, review_state, content_hash, diff_context FROM source_messages WHERE id = %s",
                    (msg_id,),
                )
                assoc, rstate, chash, dctx = cur.fetchone()
                assert (assoc, rstate, chash) == ("OWNER", "APPROVED", "hash-1")
                assert "src/retry.py" in dctx

            # Commit fact A (with exact token X_RETRY_POLICY_V2)
            p_a = CommitProposal(
                id="p-a",
                sourceId=src_id,
                sourceMessageId=msg_id,
                claim="Keep X_RETRY_POLICY_V2 enabled",
                lane="retry",
                author="@lead",
                date="2026-02-01",
                evidenceQuote="Keep X_RETRY_POLICY_V2 enabled.",
                judgment="unrelated",
            )
            commit_accepted_proposals(
                conn,
                card_id=card_id,
                proposals=[p_a],
                settings=settings,
                precomputed_embeddings=[_basis_vec(0)],
            )
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM facts WHERE card_id = %s AND claim = %s", (card_id, p_a.claim))
                fact_a_id = cur.fetchone()[0]

            # Commit fact B under a different embedding model (ADR 0006 must isolate it)
            p_b = CommitProposal(
                id="p-b",
                sourceId=src_id,
                sourceMessageId=msg_id,
                claim="Keep X_RETRY_POLICY_V2 enabled in other model",
                lane="retry",
                author="@lead",
                date="2026-02-01",
                evidenceQuote="Keep X_RETRY_POLICY_V2 enabled.",
                judgment="unrelated",
            )
            commit_accepted_proposals(
                conn,
                card_id=card_id,
                proposals=[p_b],
                settings=settings_other_model,
                precomputed_embeddings=[_basis_vec(1)],
            )

            # Commit fact C confirming fact A with confidence=0.91
            p_c = CommitProposal(
                id="p-c",
                sourceId=src_id,
                sourceMessageId=msg_id,
                claim="Confirm retry policy",
                lane="auth",
                author="@lead",
                date="2026-02-02",
                evidenceQuote="Confirm retry policy.",
                judgment="confirm",
                targetFactId=str(fact_a_id),
                confidence=0.91,
            )
            commit_accepted_proposals(
                conn,
                card_id=card_id,
                proposals=[p_c],
                settings=settings,
                precomputed_embeddings=[_basis_vec(2)],
            )

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT confirmed_count, last_confirmed_at FROM facts WHERE id = %s",
                    (fact_a_id,),
                )
                c_count, c_at = cur.fetchone()
                assert c_count == 1
                assert c_at is not None

                cur.execute(
                    "SELECT confirms_fact_id, confidence, embedding_model, embedding_dim FROM facts WHERE card_id = %s AND claim = 'Confirm retry policy'",
                    (card_id,),
                )
                conf_target, conf_score, emb_model, emb_dim = cur.fetchone()
                assert conf_target == fact_a_id
                assert conf_score == pytest.approx(0.91, abs=1e-5)
                assert emb_model == "gemini-embedding-001"
                assert emb_dim == 1536

            # Seed a legacy pre-0003 fact with NULL embedding_model/embedding_dim
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        embedding_model, embedding_dim, embedding
                    )
                    VALUES (%s, %s, %s, 'Default cache TTL is 60s', 'cache', '@a', %s,
                            'live', 'Default cache TTL is 60s', 0, 24, true, NULL, NULL, %s::vector)
                    RETURNING id
                    """,
                    (card_id, src_id, msg_id, date(2026, 2, 1), "[" + ",".join(f"{v:.7f}" for v in _basis_vec(6)) + "]"),
                )
                legacy_fact_id = cur.fetchone()[0]

            # Hybrid RRF finds fact A via FTS even with orthogonal vector (sim=0.0 < 0.95) and excludes other-embed-model
            rrf_hits = find_candidate_facts(
                conn,
                card_id=str(card_id),
                embedding=_basis_vec(5),
                top_k=5,
                min_similarity=0.95,
                embedding_model="gemini-embedding-001",
                embedding_dim=1536,
                query_text="X_RETRY_POLICY_V2",
                query_lane="retry",
                use_hybrid_rrf=True,
                lane_boost=0.01,
            )
            assert [h.id for h in rrf_hits] == [str(fact_a_id)]
            assert rrf_hits[0].author_association == "OWNER"
            assert rrf_hits[0].review_state == "APPROVED"
            assert rrf_hits[0].pr_merged is True

            # Batched hybrid RRF uses OR-tsquery and keeps NULL-metadata legacy facts visible
            batch_hits = find_candidate_facts_batch(
                conn,
                card_id=str(card_id),
                embeddings=[_basis_vec(5), _basis_vec(7)],
                top_k=5,
                min_similarity=0.95,
                embedding_model="gemini-embedding-001",
                embedding_dim=1536,
                query_texts=["X_RETRY_POLICY_V2", "Switch default cache TTL from 60s to 300s"],
                query_lanes=["retry", "cache"],
                use_hybrid_rrf=True,
                lane_boost=0.01,
            )
            assert [h.id for h in batch_hits[0]] == [str(fact_a_id)]
            assert [h.id for h in batch_hits[1]] == [str(legacy_fact_id)]

            # Seed conflict pair, verify sibling enrichment + human resolve audit + exact lane filter
            gid = uuid4()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Use Option X', 'deploy', '@a', %s, 'conflict', 'x', 0, 1, true, %s)
                    RETURNING id
                    """,
                    (card_id, src_id, msg_id, date(2026, 2, 3), gid),
                )
                fx_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO facts (
                        card_id, source_id, source_message_id, claim, lane, author, date,
                        status, evidence_quote, evidence_start, evidence_end, evidence_verified,
                        conflict_group_id
                    )
                    VALUES (%s, %s, %s, 'Use Option Y', 'deploy', '@b', %s, 'conflict', 'y', 0, 1, true, %s)
                    RETURNING id
                    """,
                    (card_id, src_id, msg_id, date(2026, 2, 4), gid),
                )
                fy_id = cur.fetchone()[0]

            enriched = load_sibling_conflict_claims(
                conn,
                card_id=str(card_id),
                neighbors_by_idx=[[_neighbor(str(fx_id), "Use Option X", group_id=str(gid))]],
            )
            assert enriched[0][0].sibling_conflict_claims == ("Use Option Y",)

            app = create_app(settings=settings, db_ping=lambda: None)

            def _override_db() -> Iterator[psycopg.Connection]:
                yield conn

            app.dependency_overrides[get_db] = _override_db
            client = TestClient(app)

            live_auth = client.get(f"/cards/{card_id}/live?lane=%20AUTH%20")
            assert live_auth.status_code == 200
            assert [f["claim"] for f in live_auth.json()["live"]] == ["Confirm retry policy"]

            resolved = client.post(
                f"/conflicts/{gid}/resolve",
                json={"winnerFactId": str(fy_id)},
            )
            assert resolved.status_code == 200

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT event_type, actor FROM facts_audit WHERE card_id = %s ORDER BY created_at, event_type",
                    (card_id,),
                )
                events = cur.fetchall()
            assert ("created", "ai") in events
            assert ("confirmed", "ai") in events
            assert ("resolved_winner", "human") in events
            assert ("killed", "human") in events
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
