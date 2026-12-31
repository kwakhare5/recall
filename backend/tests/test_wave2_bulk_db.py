from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotenv import load_dotenv

from app.api.ingest import CommitProposal
from app.config import Settings
from app.db import connect, run_migrations
from app.ingest.commit import StaleTargetError, commit_accepted_proposals
from app.ingest.service import PreparedIngest, StoredMessage, persist_prepared_ingest
from app.judge.embeddings import format_vector
from app.judge.lookup import (
    _apply_hnsw_guard,
    find_candidate_facts,
    find_candidate_facts_batch,
    reset_hnsw_guard_cache,
)

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _basis_vec(dim: int, weights: dict[int, float]) -> list[float]:
    vec = [0.0] * dim
    for idx, value in weights.items():
        vec[idx] = value
    return vec


def test_format_vector_uses_7_decimal_places() -> None:
    assert format_vector([0.123456789, -1.5, 0.0]) == "[0.1234568,-1.5000000,0.0000000]"


def test_apply_hnsw_guard_version_selection_and_caching() -> None:
    reset_hnsw_guard_cache()

    def make_fake_conn(version: str | None, *, dsn: str | None = None, autocommit: bool = False):
        executed: list[str] = []

        class _Cur:
            def __init__(self) -> None:
                self._row = (version,) if version is not None else None

            def __enter__(self) -> _Cur:
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def execute(self, sql: str, _params: tuple[object, ...] = ()) -> None:
                executed.append(" ".join(sql.split()))

            def fetchone(self) -> tuple[object, ...] | None:
                return self._row

        conn = SimpleNamespace(
            cursor=lambda: _Cur(),
            autocommit=autocommit,
            info=SimpleNamespace(dsn=dsn, transaction_status=None) if dsn is not None else None,
        )
        return conn, executed

    conn_08, sql_08 = make_fake_conn("0.8.0", dsn="postgres://db-08/recall")
    _apply_hnsw_guard(conn_08)  # type: ignore[arg-type]
    assert sql_08 == [
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
        "SET LOCAL hnsw.iterative_scan = relaxed_order",
    ]

    # Second call on same DSN skips extversion lookup, still sets transaction-local GUC.
    _apply_hnsw_guard(conn_08)  # type: ignore[arg-type]
    assert sql_08 == [
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
        "SET LOCAL hnsw.iterative_scan = relaxed_order",
        "SET LOCAL hnsw.iterative_scan = relaxed_order",
    ]

    conn_07, sql_07 = make_fake_conn("0.7.4", dsn="postgres://db-07/recall")
    _apply_hnsw_guard(conn_07)  # type: ignore[arg-type]
    assert sql_07 == [
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
        "SET LOCAL hnsw.ef_search = 100",
    ]

    conn_rc, sql_rc = make_fake_conn("0.8.1-rc1", dsn="postgres://db-rc/recall")
    _apply_hnsw_guard(conn_rc)  # type: ignore[arg-type]
    assert sql_rc[-1] == "SET LOCAL hnsw.iterative_scan = relaxed_order"

    conn_auto, sql_auto = make_fake_conn("0.8.0", dsn="postgres://db-auto/recall", autocommit=True)
    _apply_hnsw_guard(conn_auto)  # type: ignore[arg-type]
    assert sql_auto == []

    # Cache reset re-queries extversion.
    reset_hnsw_guard_cache()
    _apply_hnsw_guard(conn_08)  # type: ignore[arg-type]
    assert sql_08.count("SELECT extversion FROM pg_extension WHERE extname = 'vector'") == 2


def test_apply_hnsw_guard_does_not_swallow_db_errors() -> None:
    reset_hnsw_guard_cache()

    class _RaisingCur:
        def __enter__(self) -> _RaisingCur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, _params: tuple[object, ...] = ()) -> None:
            raise AssertionError(f"Unhandled SQL: {sql}")

        def fetchone(self) -> None:
            return None

    fake_conn = SimpleNamespace(cursor=lambda: _RaisingCur())
    with pytest.raises(AssertionError, match="pg_extension"):
        _apply_hnsw_guard(fake_conn)  # type: ignore[arg-type]


def test_find_candidate_facts_binds_vector_once_via_cte() -> None:
    reset_hnsw_guard_cache()
    queries: list[tuple[str, tuple[object, ...]]] = []

    class _Cur:
        def __enter__(self) -> _Cur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            queries.append((" ".join(sql.split()), params))

        def fetchone(self) -> tuple[object, ...]:
            return ("0.8.0",)

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    conn = SimpleNamespace(cursor=lambda: _Cur())
    find_candidate_facts(conn, card_id="card-1", embedding=[1.0, 0.0], top_k=5, min_similarity=0.65)  # type: ignore[arg-type]

    main_sql, main_params = queries[-1]
    assert "WITH q AS (SELECT %s::vector AS emb)" in main_sql
    assert main_sql.count("%s::vector") == 1
    assert len(main_params) == 4
    assert main_params[0] == "[1.0000000,0.0000000]"


def test_find_candidate_facts_batch_single_query_order_and_empty_case() -> None:
    reset_hnsw_guard_cache()
    queries: list[tuple[str, tuple[object, ...]]] = []

    class _Cur:
        def __enter__(self) -> _Cur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            queries.append((" ".join(sql.split()), params))

        def fetchone(self) -> tuple[object, ...]:
            return ("0.8.0",)

        def fetchall(self) -> list[tuple[object, ...]]:
            return [
                (0, "f-0a", "Claim 0a", "auth", "@a", date(2026, 1, 1), "live", "q0a", None, 0.95, "issue:1"),
                (0, "f-0b", "Claim 0b", "auth", "@b", date(2026, 1, 2), "conflict", "q0b", "g-1", 0.80, "comment:2"),
                (2, "f-2a", "Claim 2a", "cache", "@c", date(2026, 1, 3), "live", "q2a", None, 0.91, None),
            ]

    conn = SimpleNamespace(cursor=lambda: _Cur())

    assert find_candidate_facts_batch(conn, card_id="card-1", embeddings=[]) == []  # type: ignore[arg-type]
    assert queries == []

    assert find_candidate_facts_batch(conn, card_id="card-1", embeddings=[[1.0, 0.0]], top_k=0) == [[]]  # type: ignore[arg-type]
    assert queries == []

    grouped = find_candidate_facts_batch(
        conn,
        card_id="card-1",
        embeddings=[[1.0, 0.0], [], [0.0, 1.0]],
        top_k=5,
        min_similarity=0.65,
    )  # type: ignore[arg-type]

    data_queries = [q for q in queries if "UNNEST(" in q[0]]
    assert len(data_queries) == 1
    sql, params = data_queries[0]
    assert "CROSS JOIN LATERAL" in sql
    assert params[0] == ["[1.0000000,0.0000000]", "[0.0000000,1.0000000]"]
    assert params[1] == [0, 2]
    assert params[2] == "card-1"

    assert [n.id for n in grouped[0]] == ["f-0a", "f-0b"]
    assert [n.message_kind for n in grouped[0]] == ["issue", "comment"]
    assert grouped[1] == []
    assert [n.id for n in grouped[2]] == ["f-2a"]
    assert grouped[2][0].message_kind == "raw"


def test_persist_prepared_ingest_bulk_inserts_messages_in_one_query() -> None:
    executed: list[tuple[str, tuple[object, ...]]] = []
    source_uuid = uuid4()
    existing_msg_uuid = uuid4()
    new_msg_uuid_1 = uuid4()
    new_msg_uuid_2 = uuid4()

    class _Cur:
        def __init__(self) -> None:
            self._rows: list[tuple[object, ...]] = []

        def __enter__(self) -> _Cur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            norm = " ".join(sql.split())
            executed.append((norm, params))
            self._rows = []
            if norm.startswith("INSERT INTO source_messages"):
                # Simulate ext_id 'comment:2' already existing (conflict skipped).
                self._rows = [
                    (new_msg_uuid_1, "issue:1"),
                    (new_msg_uuid_2, "comment:3"),
                ]
            elif norm.startswith("SELECT id, external_message_id FROM source_messages"):
                self._rows = [(existing_msg_uuid, "comment:2")]

        def fetchone(self) -> tuple[object, ...] | None:
            return list(self._rows)[0] if self._rows else None

        def fetchall(self) -> list[tuple[object, ...]]:
            return list(self._rows)

    conn = SimpleNamespace(cursor=lambda: _Cur())
    msgs = [
        StoredMessage("t1", str(source_uuid), "issue:1", "@a", datetime(2026, 1, 1, tzinfo=timezone.utc), "b1"),
        StoredMessage("t2", str(source_uuid), "comment:2", "@b", datetime(2026, 1, 2, tzinfo=timezone.utc), "b2"),
        StoredMessage("t3", str(source_uuid), "comment:3", "@c", datetime(2026, 1, 3, tzinfo=timezone.utc), "b3"),
    ]
    prepared = PreparedIngest(
        source_id=str(source_uuid),
        reused_source=True,
        kind="github_issue",
        title="Thread",
        author="@a",
        source_date=date(2026, 1, 1),
        url="https://github.com/acme/repo/issues/1",
        body="b1",
        new_messages=msgs,
        skipped_count=0,
    )

    actual_source_id, id_map = persist_prepared_ingest(conn, card_id="card-1", prepared=prepared)  # type: ignore[arg-type]

    assert actual_source_id == str(source_uuid)
    assert id_map == {
        "issue:1": str(new_msg_uuid_1),
        "comment:2": str(existing_msg_uuid),
        "comment:3": str(new_msg_uuid_2),
    }
    assert any(sql.startswith("SELECT pg_advisory_xact_lock") for sql, _ in executed)
    inserts = [sql for sql, _ in executed if sql.startswith("INSERT INTO source_messages")]
    assert len(inserts) == 1
    assert "UNNEST(" in inserts[0]
    fallback_selects = [
        (sql, params)
        for sql, params in executed
        if sql.startswith("SELECT id, external_message_id FROM source_messages")
    ]
    assert len(fallback_selects) == 1
    assert fallback_selects[0][1] == (str(source_uuid), ["comment:2"])


def test_commit_accepted_proposals_bulk_insert_and_intra_batch_semantics() -> None:
    card_id = uuid4()
    src_id = uuid4()
    msg_id = uuid4()
    old_gid = uuid4()
    fa_id = uuid4()
    fb_id = uuid4()
    executed: list[tuple[str, tuple[object, ...]]] = []
    inserted_facts: dict[UUID, dict[str, object]] = {}
    db_facts: dict[UUID, dict[str, object]] = {
        fa_id: {"id": fa_id, "conflict_group_id": old_gid, "status": "conflict"},
        fb_id: {"id": fb_id, "conflict_group_id": old_gid, "status": "conflict"},
    }
    rolled_back = False
    committed = False

    class _Cur:
        def __init__(self) -> None:
            self._rows: list[tuple[object, ...]] = []
            self.rowcount = 0

        def __enter__(self) -> _Cur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            norm = " ".join(sql.split())
            executed.append((norm, params))
            self._rows = []
            self.rowcount = 0
            if norm.startswith("SELECT to_regclass"):
                self._rows = [(False,)]
                return
            if norm.startswith("SELECT pg_advisory_xact_lock"):
                return
            elif "LOWER(TRIM(claim))" in norm:
                self._rows = []
                return
            elif "FROM source_messages sm JOIN sources s" in norm:
                self._rows = [(src_id, msg_id, "Drop A. Use B. Challenge Drop A. Kept live.")]
            elif "SELECT id, conflict_group_id, status FROM facts" in norm:
                for fid in params[0]:
                    row = db_facts[fid]
                    self._rows.append((row["id"], row["conflict_group_id"], row["status"]))
            elif "SELECT id, conflict_group_id FROM facts WHERE conflict_group_id = ANY" in norm:
                gids = set(params[0])
                for row in db_facts.values():
                    if row["conflict_group_id"] in gids and row["status"] != "dead":
                        self._rows.append((row["id"], row["conflict_group_id"]))
            elif norm.startswith("INSERT INTO facts"):
                (
                    _cid, ids, src_ids, msg_ids, claims, lanes, authors, dates,
                    statuses, quotes, starts, ends, verifieds, replaces, gids, embeds,
                ) = params
                for i, fid in enumerate(ids):
                    rec = {
                        "id": fid,
                        "source_id": src_ids[i],
                        "source_message_id": msg_ids[i],
                        "claim": claims[i],
                        "lane": lanes[i],
                        "author": authors[i],
                        "date": dates[i],
                        "status": statuses[i],
                        "evidence_quote": quotes[i],
                        "evidence_start": starts[i],
                        "evidence_end": ends[i],
                        "evidence_verified": verifieds[i],
                        "replaces_fact_id": replaces[i],
                        "conflict_group_id": gids[i],
                        "embedding": embeds[i],
                        "killed_by_fact_id": None,
                    }
                    inserted_facts[fid] = rec
                    db_facts[fid] = rec
                self.rowcount = len(ids)
            elif norm.startswith("UPDATE facts SET status = 'dead'"):
                killer_id, reason, killed_on_date, target_id = params
                # FK check: killer_id must already exist from bulk INSERT.
                assert killer_id in db_facts
                row = db_facts[target_id]
                row["status"] = "dead"
                row["conflict_group_id"] = None
                row["killed_by_fact_id"] = killer_id
                row["killed_reason"] = reason
                row["killed_on_date"] = killed_on_date
                self.rowcount = 1
            elif norm.startswith("UPDATE facts SET status = 'live', conflict_group_id = NULL"):
                target_id = params[0]
                db_facts[target_id]["status"] = "live"
                db_facts[target_id]["conflict_group_id"] = None
                self.rowcount = 1
            elif norm.startswith("UPDATE facts SET status = 'conflict'"):
                gid, target_id = params
                db_facts[target_id]["status"] = "conflict"
                db_facts[target_id]["conflict_group_id"] = gid
                self.rowcount = 1
            else:
                raise AssertionError(f"Unhandled SQL: {norm}")

        def fetchone(self) -> tuple[object, ...] | None:
            return list(self._rows)[0] if self._rows else None

        def fetchall(self) -> list[tuple[object, ...]]:
            return list(self._rows)

    def _commit() -> None:
        nonlocal committed
        committed = True

    def _rollback() -> None:
        nonlocal rolled_back
        rolled_back = True

    conn = SimpleNamespace(cursor=lambda: _Cur(), commit=_commit, rollback=_rollback)
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gemini-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=4,
    )
    p0_id = str(uuid4())
    rejected_id = str(uuid4())
    proposals = [
        CommitProposal(
            id=p0_id,
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Drop A",
            lane="cache",
            author="@dev",
            date="2026-02-01",
            evidenceQuote="Drop A.",
            judgment="kill",
            targetFactId=str(fa_id),
            reason="Deprecated.",
        ),
        CommitProposal(
            id=str(uuid4()),
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Challenge B",
            lane="cache",
            author="@dev",
            date="2026-02-02",
            evidenceQuote="Use B.",
            judgment="conflict",
            targetFactId=str(fb_id),
        ),
        CommitProposal(
            id=str(uuid4()),
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Challenge Drop A",
            lane="cache",
            author="@dev",
            date="2026-02-03",
            evidenceQuote="Challenge Drop A.",
            judgment="conflict",
            targetFactId=p0_id,
        ),
        CommitProposal(
            id=str(uuid4()),
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Kept live",
            lane="cache",
            author="@dev",
            date="2026-02-04",
            evidenceQuote="Kept live.",
            judgment="kill",
            targetFactId=rejected_id,
        ),
    ]
    embeddings = [_basis_vec(4, {i: 1.0}) for i in range(4)]

    commit_accepted_proposals(
        conn,  # type: ignore[arg-type]
        card_id=card_id,
        proposals=proposals,
        settings=settings,
        precomputed_embeddings=embeddings,
        rejected_proposal_ids={rejected_id},
    )

    assert committed is True
    assert rolled_back is False
    insert_indices = [i for i, (sql, _) in enumerate(executed) if sql.startswith("INSERT INTO facts")]
    update_indices = [i for i, (sql, _) in enumerate(executed) if sql.startswith("UPDATE facts")]
    assert len(insert_indices) == 1
    assert "UNNEST(" in executed[insert_indices[0]][0]
    assert all(u_idx > insert_indices[0] for u_idx in update_indices)

    by_claim = {str(row["claim"]): row for row in inserted_facts.values()}
    assert db_facts[fa_id]["status"] == "dead"
    assert db_facts[fa_id]["killed_by_fact_id"] == by_claim["Drop A"]["id"]
    assert by_claim["Drop A"]["replaces_fact_id"] == fa_id
    # fb was promoted from old_gid when fa was killed, so Challenge B gets a NEW group.
    assert db_facts[fb_id]["status"] == "conflict"
    assert db_facts[fb_id]["conflict_group_id"] != old_gid
    assert by_claim["Challenge B"]["conflict_group_id"] == db_facts[fb_id]["conflict_group_id"]
    # Intra-batch conflict target resolves to Drop A's pre-assigned UUID.
    assert by_claim["Drop A"]["status"] == "conflict"
    assert by_claim["Challenge Drop A"]["conflict_group_id"] == by_claim["Drop A"]["conflict_group_id"]
    # Rejected target demotes proposal to unrelated live fact.
    assert by_claim["Kept live"]["status"] == "live"
    assert by_claim["Kept live"]["replaces_fact_id"] is None

    # Double-kill of same target inside one batch raises StaleTargetError and rolls back.
    db_facts_2: dict[UUID, dict[str, object]] = {
        fa_id: {"id": fa_id, "conflict_group_id": None, "status": "live"},
    }
    rolled_back_2 = False

    class _Cur2(_Cur):
        def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
            norm = " ".join(sql.split())
            if norm.startswith("SELECT to_regclass"):
                self._rows = [(False,)]
                return
            if norm.startswith("SELECT pg_advisory_xact_lock"):
                return
            elif "LOWER(TRIM(claim))" in norm:
                self._rows = []
                return
            elif "FROM source_messages sm JOIN sources s" in norm:
                self._rows = [(src_id, msg_id, "Kill 1. Kill 2.")]
                return
            if "SELECT id, conflict_group_id, status FROM facts" in norm:
                self._rows = [(fa_id, db_facts_2[fa_id]["conflict_group_id"], db_facts_2[fa_id]["status"])]
                return
            raise AssertionError(f"Should not execute after StaleTargetError: {norm}")

    def _rollback_2() -> None:
        nonlocal rolled_back_2
        rolled_back_2 = True

    conn_2 = SimpleNamespace(cursor=lambda: _Cur2(), commit=lambda: None, rollback=_rollback_2)
    double_kill = [
        CommitProposal(
            id=str(uuid4()),
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Kill 1",
            lane="cache",
            author="@dev",
            date="2026-02-01",
            evidenceQuote="Kill 1.",
            judgment="kill",
            targetFactId=str(fa_id),
        ),
        CommitProposal(
            id=str(uuid4()),
            sourceId=str(src_id),
            sourceMessageId=str(msg_id),
            claim="Kill 2",
            lane="cache",
            author="@dev",
            date="2026-02-02",
            evidenceQuote="Kill 2.",
            judgment="kill",
            targetFactId=str(fa_id),
        ),
    ]
    with pytest.raises(StaleTargetError):
        commit_accepted_proposals(
            conn_2,  # type: ignore[arg-type]
            card_id=card_id,
            proposals=double_kill,
            settings=settings,
            precomputed_embeddings=embeddings[:2],
        )
    assert rolled_back_2 is True


def test_real_neon_bulk_ops_and_hnsw_guard() -> None:
    url = _get_database_url()
    run_migrations(url)
    reset_hnsw_guard_cache()
    dim = 1536
    v0 = _basis_vec(dim, {0: 1.0})
    v1 = _basis_vec(dim, {1: 1.0})
    v2 = _basis_vec(dim, {0: 0.8, 1: 0.6})

    with connect(url) as conn:
        original_commit = conn.commit
        conn.commit = lambda: None  # type: ignore[method-assign]
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO cards (name, subtitle) VALUES (%s, 'wave2-bulk') RETURNING id",
                    (f"wave2-{uuid4().hex[:8]}",),
                )
                card_id = cur.fetchone()[0]

            source_id_tmp = str(uuid4())
            msgs = [
                StoredMessage(str(uuid4()), source_id_tmp, "issue:1", "@maya", datetime(2026, 2, 1, tzinfo=timezone.utc), "Use Redis."),
                StoredMessage(str(uuid4()), source_id_tmp, "comment:2", "@dev", datetime(2026, 2, 2, tzinfo=timezone.utc), "Switch to Valkey."),
            ]
            prepared = PreparedIngest(
                source_id=source_id_tmp,
                reused_source=False,
                kind="github_issue",
                title="Cache thread",
                author="@maya",
                source_date=date(2026, 2, 1),
                url=f"https://github.com/acme/wave2/issues/{uuid4().hex[:6]}",
                body="Use Redis.",
                new_messages=msgs,
                skipped_count=0,
            )
            src_id, id_map = persist_prepared_ingest(conn, card_id=str(card_id), prepared=prepared)
            assert set(id_map.keys()) == {"issue:1", "comment:2"}

            # Re-persist same messages (conflict path) -> returns identical IDs.
            reused = PreparedIngest(
                source_id=src_id,
                reused_source=True,
                kind=prepared.kind,
                title=prepared.title,
                author=prepared.author,
                source_date=prepared.source_date,
                url=prepared.url,
                body=prepared.body,
                new_messages=[
                    msgs[0],
                    StoredMessage(str(uuid4()), src_id, "comment:3", "@sam", datetime(2026, 2, 3, tzinfo=timezone.utc), "Keep Valkey."),
                ],
                skipped_count=0,
            )
            _, id_map_2 = persist_prepared_ingest(conn, card_id=str(card_id), prepared=reused)
            assert id_map_2["issue:1"] == id_map["issue:1"]
            assert "comment:3" in id_map_2

            settings = Settings(
                database_url="postgres://unused",
                groq_api_key="groq-test",
                gemini_api_key="gemini-test",
                extraction_model="extract-model",
                judgment_model="judge-model",
                embedding_dim=dim,
            )
            p0_id = str(uuid4())
            p1_id = str(uuid4())
            proposals = [
                CommitProposal(
                    id=p0_id,
                    sourceId=src_id,
                    sourceMessageId=id_map["issue:1"],
                    claim="Use Redis",
                    lane="cache",
                    author="@maya",
                    date="2026-02-01",
                    evidenceQuote="Use Redis.",
                    judgment="unrelated",
                ),
                CommitProposal(
                    id=p1_id,
                    sourceId=src_id,
                    sourceMessageId=id_map["comment:2"],
                    claim="Switch to Valkey",
                    lane="cache",
                    author="@dev",
                    date="2026-02-02",
                    evidenceQuote="Switch to Valkey.",
                    judgment="kill",
                    targetFactId=p0_id,
                    reason="Valkey replaces Redis.",
                ),
                CommitProposal(
                    id=str(uuid4()),
                    sourceId=src_id,
                    sourceMessageId=id_map_2["comment:3"],
                    claim="Keep Valkey",
                    lane="cache",
                    author="@sam",
                    date="2026-02-03",
                    evidenceQuote="Keep Valkey.",
                    judgment="unrelated",
                ),
            ]
            commit_accepted_proposals(
                conn,
                card_id=card_id,
                proposals=proposals,
                settings=settings,
                precomputed_embeddings=[v0, v1, v2],
            )

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, claim, status, replaces_fact_id, killed_by_fact_id FROM facts WHERE card_id = %s",
                    (card_id,),
                )
                by_claim = {row[1]: row for row in cur.fetchall()}
            assert by_claim["Use Redis"][2] == "dead"
            assert by_claim["Use Redis"][4] == by_claim["Switch to Valkey"][0]
            assert by_claim["Switch to Valkey"][3] == by_claim["Use Redis"][0]
            assert by_claim["Keep Valkey"][2] == "live"

            # Batch lookup matches single-vector lookup.
            batch = find_candidate_facts_batch(
                conn,
                card_id=str(card_id),
                embeddings=[v1, v2],
                top_k=5,
                min_similarity=0.5,
            )
            single_1 = find_candidate_facts(conn, card_id=str(card_id), embedding=v1, top_k=5, min_similarity=0.5)
            single_2 = find_candidate_facts(conn, card_id=str(card_id), embedding=v2, top_k=5, min_similarity=0.5)
            assert [n.id for n in batch[0]] == [n.id for n in single_1]
            assert [n.id for n in batch[1]] == [n.id for n in single_2]
            assert len(batch[0]) == 2
        finally:
            conn.commit = original_commit  # type: ignore[method-assign]
            conn.rollback()
