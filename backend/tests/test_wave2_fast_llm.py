from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app.config import Settings, load_settings
from app.extract.client import (
    FACT_BATCH_SCHEMA,
    SYSTEM_PROMPT as EXTRACT_SYSTEM_PROMPT,
    CandidateFact,
    _chunk_messages,
    extract_facts,
)
from app.groq import groq_chat_json, strip_json_fences
from app.ingest.embedding_cache import cache_key, embedding_cache
from app.ingest.service import StoredMessage
from app.ingest.workflow import build_proposals
from app.judge.engine import (
    BATCH_JUDGMENT_SCHEMA,
    BatchJudgmentItem,
    JudgmentResult,
    judge_facts_batch,
)
from app.judge.lookup import NeighborFact


def _msg(
    msg_id: str,
    body: str,
    *,
    author: str = "@maya",
    posted_at: datetime | None = None,
    external_id: str | None = None,
) -> StoredMessage:
    return StoredMessage(
        id=msg_id,
        source_id="src-1",
        external_message_id=external_id or f"comment:{msg_id}",
        author=author,
        posted_at=posted_at or datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc),
        body=body,
    )


def _neighbor(fact_id: str, claim: str = "Use JWTs", similarity: float = 0.85) -> NeighborFact:
    return NeighborFact(
        id=fact_id,
        claim=claim,
        lane="auth",
        author="@dev",
        date=date(2026, 1, 10),
        status="live",
        evidence_quote=claim,
        conflict_group_id=None,
        similarity=similarity,
    )


def _settings(**overrides: object) -> Settings:
    base = dict(
        database_url="postgres://unused",
        groq_api_key="groq-test",
        gemini_api_key="gem-test",
        extraction_model="extract-model",
        judgment_model="judge-model",
        embedding_dim=4,
    )
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_load_settings_parses_wave2_optional_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-test")
    monkeypatch.setenv("EXTRACTION_MODEL", "m1")
    monkeypatch.delenv("CHAT_MAX_TOKENS", raising=False)
    monkeypatch.delenv("EXTRACT_MAX_CHUNK_CHARS", raising=False)
    monkeypatch.delenv("CHAT_REASONING_EFFORT", raising=False)

    defaults = load_settings(env_file=None)
    assert defaults.chat_max_tokens is None
    assert defaults.extract_max_chunk_chars == 8000
    assert defaults.chat_reasoning_effort is None

    monkeypatch.setenv("CHAT_MAX_TOKENS", "512")
    monkeypatch.setenv("EXTRACT_MAX_CHUNK_CHARS", "4000")
    monkeypatch.setenv("CHAT_REASONING_EFFORT", "low")
    custom = load_settings(env_file=None)
    assert custom.chat_max_tokens == 512
    assert custom.extract_max_chunk_chars == 4000
    assert custom.chat_reasoning_effort == "low"

    for bad in ("0", "-5", "nope"):
        monkeypatch.setenv("CHAT_MAX_TOKENS", bad)
        with pytest.raises(RuntimeError, match="CHAT_MAX_TOKENS"):
            load_settings(env_file=None)

    monkeypatch.delenv("CHAT_MAX_TOKENS", raising=False)
    for bad in ("0", "-10", "xyz"):
        monkeypatch.setenv("EXTRACT_MAX_CHUNK_CHARS", bad)
        with pytest.raises(RuntimeError, match="EXTRACT_MAX_CHUNK_CHARS"):
            load_settings(env_file=None)


def test_extraction_schema_omits_author_date_and_fills_server_side() -> None:
    item_schema = FACT_BATCH_SCHEMA["properties"]["facts"]["items"]
    assert "author" not in item_schema["properties"]
    assert "date" not in item_schema["properties"]
    assert "author" not in item_schema["required"]
    assert "date" not in item_schema["required"]
    assert '"author"' not in EXTRACT_SYSTEM_PROMPT
    assert '"date"' not in EXTRACT_SYSTEM_PROMPT

    source_msg = _msg(
        "m1",
        "Use session cookies for web auth.",
        author="@real-author",
        posted_at=datetime(2026, 2, 14, 18, 30, tzinfo=timezone.utc),
    )

    def handler(_: httpx.Request) -> httpx.Response:
        # Even if a non-strict model tries to hallucinate author/date, server metadata wins.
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
                                            "source_message_id": "m1",
                                            "claim": "Web auth uses session cookies",
                                            "lane": "Auth",
                                            "author": "@spoofed",
                                            "date": "1999-01-01",
                                            "evidence_quote": "Use session cookies for web auth.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts([source_msg], api_key="k", model="m", client=client)

    assert len(facts) == 1
    assert facts[0].author == "@real-author"
    assert facts[0].date == "2026-02-14"
    assert facts[0].lane == "auth"
    assert facts[0].evidence_verified is True


def test_chunk_messages_packs_short_messages_and_isolates_oversized_body() -> None:
    msgs = [
        _msg("1", "a" * 30),
        _msg("2", "b" * 30),
        _msg("3", "c" * 30),
        _msg("4", "X" * 150),  # oversized PR body
        _msg("5", "d" * 20),
        _msg("6", "e" * 20),
    ]
    chunks = _chunk_messages(msgs, max_messages=6, max_chars=100)
    assert [[m.id for m in c] for c in chunks] == [["1", "2", "3"], ["4"], ["5", "6"]]

    # Also verify max_messages cap holds even when char budget is large.
    short_msgs = [_msg(str(i), "hi") for i in range(8)]
    capped = _chunk_messages(short_msgs, max_messages=6, max_chars=8000)
    assert [len(c) for c in capped] == [6, 2]

    # When extract_facts receives max_chunk_chars, it packs short messages and isolates oversized bodies.
    seen_chunks: list[list[str]] = []
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    ordered = [
        _msg(m.id, m.body, posted_at=t0 + timedelta(minutes=idx))
        for idx, m in enumerate(msgs)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payload = json.loads(body["messages"][1]["content"])
        seen_chunks.append([m["source_message_id"] for m in payload["messages"]])
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"facts": []}'}}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        extract_facts(
            ordered,
            api_key="k",
            model="m",
            batch_size=2,
            max_chunk_chars=100,
            client=client,
        )

    assert seen_chunks == [["1", "2"], ["3"], ["4"], ["5", "6"]]


def test_parallel_extraction_preserves_order_and_guards_before_call_with_lock() -> None:
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    messages = [
        _msg(f"m{i}", f"Decision {i}.", posted_at=t0 + timedelta(minutes=i), external_id=f"c:{i}")
        for i in range(6)
    ]

    active_pace = 0
    max_active_pace = 0
    pace_calls = 0

    def before_call() -> None:
        nonlocal active_pace, max_active_pace, pace_calls
        pace_calls += 1
        active_pace += 1
        if active_pace > max_active_pace:
            max_active_pace = active_pace
        time.sleep(0.015)
        active_pace -= 1

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payload = json.loads(body["messages"][1]["content"])
        chunk_msgs = payload["messages"]
        # Delay earlier chunks longer so out-of-order completion is guaranteed without ordering.
        if chunk_msgs[0]["source_message_id"] == "m0":
            time.sleep(0.05)
        elif chunk_msgs[0]["source_message_id"] == "m2":
            time.sleep(0.025)
        facts = [
            {
                "source_message_id": m["source_message_id"],
                "claim": m["body"],
                "lane": "general",
                "evidence_quote": m["body"],
            }
            for m in chunk_msgs
        ]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"facts": facts})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            messages,
            api_key="k",
            model="m",
            batch_size=2,
            parallel=True,
            client=client,
            usage_out=usage_total,
            before_call=before_call,
        )

    assert [f.source_message_id for f in facts] == [f"m{i}" for i in range(6)]
    assert pace_calls == 3
    assert max_active_pace == 1
    assert usage_total == {"prompt_tokens": 30, "completion_tokens": 15, "total_tokens": 45}


def test_groq_chat_json_sends_caps_and_strips_fences_in_fallback_mode() -> None:
    assert strip_json_fences('```json\n{"ok": true}\n```') == '{"ok": true}'
    assert strip_json_fences('```\n{"ok": true}\n```') == '{"ok": true}'
    assert strip_json_fences('{"ok": true}') == '{"ok": true}'

    seen_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if len(seen_bodies) == 1:
            return httpx.Response(400, json={"error": {"message": "json_schema not supported"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '```json\n{"facts": []}\n```'}}]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content, _ = groq_chat_json(
            api_key="k",
            model="thinking-model",
            system_prompt="sys",
            user_prompt="user",
            max_tokens=256,
            reasoning_effort="low",
            json_schema=FACT_BATCH_SCHEMA,
            client=client,
        )

    assert content == '{"facts": []}'
    assert seen_bodies[0]["max_tokens"] == 256
    assert seen_bodies[0]["reasoning_effort"] == "low"
    assert seen_bodies[1]["response_format"] == {"type": "json_object"}
    assert seen_bodies[1]["max_tokens"] == 256
    assert seen_bodies[1]["reasoning_effort"] == "low"

    # When omitted, neither optional field appears in the request body.
    plain_bodies: list[dict[str, object]] = []

    def plain_handler(request: httpx.Request) -> httpx.Response:
        plain_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    with httpx.Client(transport=httpx.MockTransport(plain_handler)) as client:
        groq_chat_json(api_key="k", model="m", system_prompt="s", user_prompt="u", client=client)

    assert "max_tokens" not in plain_bodies[0]
    assert "reasoning_effort" not in plain_bodies[0]


def test_build_proposals_skips_embeddings_on_global_cache_hits() -> None:
    embedding_cache.clear()
    settings = _settings(embedding_dim=4)
    cached_vec = [1.0, 0.0, 0.0, 0.0]
    embedding_cache.set(cache_key("Use Redis for caching", settings), cached_vec)

    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    messages = [_msg("m1", "Use Redis for caching. Use Postgres. Use Postgres.", posted_at=t0)]

    def fake_extract(_msgs, **_kwargs) -> list[CandidateFact]:
        return [
            CandidateFact("m1", "  use   redis for caching ", "cache", "@maya", "2026-03-01", "Use Redis for caching.", 0, 22, True),
            CandidateFact("m1", "Use Postgres", "db", "@maya", "2026-03-01", "Use Postgres.", 23, 36, True),
            CandidateFact("m1", "use postgres", "db", "@maya", "2026-03-01", "Use Postgres.", 37, 50, True),
        ]

    embed_calls: list[str] = []

    def fake_embed(text: str, **_kwargs) -> list[float]:
        embed_calls.append(text)
        return [0.0, 1.0, 0.0, 0.0]

    proposals = build_proposals(
        None,
        card_id=uuid4(),
        source_id="src-1",
        source_label="PR #1",
        new_messages=messages,
        settings=settings,
        extract_fn=fake_extract,
        embed_fn=fake_embed,
        judge_fn=lambda **_kwargs: JudgmentResult("unrelated", None, "fake"),
        find_neighbors=lambda _v: [],
    )

    assert len(proposals) == 3
    # Cached claim skipped; duplicate missing claim embedded only once.
    assert embed_calls == ["Use Postgres"]


def test_judge_facts_batch_single_http_call_and_validates_target_ids() -> None:
    calls = 0
    seen_schema: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        seen_schema.update(body["response_format"])
        content = {
            "judgments": [
                {
                    "id": "item-a",
                    "judgment": "kill",
                    "target_fact_id": "n-a",
                    "reason": "Replaces old auth choice.",
                },
                {
                    "id": "item-b",
                    # Target belongs to item-a, not item-b -> downgraded to unrelated.
                    "judgment": "confirm",
                    "target_fact_id": "n-a",
                    "reason": "Wrong target id.",
                },
            ]
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    items = [
        BatchJudgmentItem("item-a", "Use cookies", "@maya", "2026-03-01", [_neighbor("n-a")]),
        BatchJudgmentItem("item-empty", "Use Figtree", "@maya", "2026-03-01", []),
        BatchJudgmentItem("item-b", "Limit is 60/min", "@dev", "2026-03-02", [_neighbor("n-b", "Limit is 60/min")]),
    ]
    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = judge_facts_batch(
            items,
            api_key="k",
            model="m",
            client=client,
            usage_out=usage_total,
            max_tokens=300,
            reasoning_effort="low",
        )

    assert calls == 1
    assert seen_schema["json_schema"]["schema"] == BATCH_JUDGMENT_SCHEMA  # type: ignore[index]
    assert usage_total == {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70}
    assert results[0].judgment == "kill"
    assert results[0].target_fact_id == "n-a"
    assert results[1].judgment == "unrelated"
    assert results[1].target_fact_id is None
    assert results[2].judgment == "unrelated"
    assert results[2].target_fact_id is None
    assert "unknown target fact" in results[2].reason.lower()


@pytest.mark.parametrize(
    "bad_batch_content",
    [
        "{not json",
        json.dumps({"judgments": [{"id": "item-a", "judgment": "confirm", "target_fact_id": "n-a", "reason": "Missing item-b."}]}),
        json.dumps(
            {
                "judgments": [
                    {"id": "item-a", "judgment": "confirm", "target_fact_id": "n-a", "reason": "dup 1"},
                    {"id": "item-a", "judgment": "confirm", "target_fact_id": "n-a", "reason": "dup 2"},
                ]
            }
        ),
    ],
)
def test_judge_facts_batch_falls_back_to_single_calls_on_invalid_batch(bad_batch_content: str) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        schema_name = body["response_format"]["json_schema"]["name"]
        calls.append(schema_name)
        if schema_name == "fact_judgment_batch":
            return httpx.Response(200, json={"choices": [{"message": {"content": bad_batch_content}}]})
        payload = json.loads(body["messages"][1]["content"])
        target_id = payload["existing_candidates"][0]["id"]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "confirm",
                                    "target_fact_id": target_id,
                                    "reason": f"Single fallback for {target_id}.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    items = [
        {"id": "item-a", "claim": "Claim A", "author": "@a", "date": "2026-03-01", "candidates": [_neighbor("n-a")]},
        {"id": "item-b", "claim": "Claim B", "author": "@b", "date": "2026-03-02", "candidates": [_neighbor("n-b")]},
    ]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = judge_facts_batch(items, api_key="k", model="m", client=client)

    assert calls == ["fact_judgment_batch", "fact_judgment", "fact_judgment"]
    assert [(r.judgment, r.target_fact_id) for r in results] == [("confirm", "n-a"), ("confirm", "n-b")]


def test_build_proposals_batches_independent_single_item_components() -> None:
    embedding_cache.clear()
    settings = _settings(embedding_dim=4, chat_max_tokens=200, chat_reasoning_effort="low")
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    messages = [_msg("m1", "Alpha. Beta. Gamma.", posted_at=t0)]

    def fake_extract(_msgs, **_kwargs) -> list[CandidateFact]:
        return [
            CandidateFact("m1", "Alpha", "a", "@maya", "2026-03-01", "Alpha.", 0, 6, True),
            CandidateFact("m1", "Beta", "b", "@maya", "2026-03-01", "Beta.", 7, 12, True),
            CandidateFact("m1", "Gamma", "c", "@maya", "2026-03-01", "Gamma.", 13, 19, True),
        ]

    # Orthogonal vectors -> 3 independent single-item components.
    vec_map = {
        "Alpha": [1.0, 0.0, 0.0, 0.0],
        "Beta": [0.0, 1.0, 0.0, 0.0],
        "Gamma": [0.0, 0.0, 1.0, 0.0],
    }

    def fake_find(vec: list[float]) -> list[NeighborFact]:
        if vec[0] == 1.0:
            return [_neighbor("n-alpha", "Old alpha")]
        if vec[1] == 1.0:
            return [_neighbor("n-beta", "Old beta")]
        return []  # Gamma has no neighbors -> skipped with no LLM call.

    judge_calls: list[dict[str, object]] = []
    lock = threading.Lock()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        with lock:
            judge_calls.append(body)
        payload = json.loads(body["messages"][1]["content"])
        judgments = [
            {
                "id": item["id"],
                "judgment": "confirm",
                "target_fact_id": item["existing_candidates"][0]["id"],
                "reason": f"Confirmed {item['new_fact']['claim']}.",
            }
            for item in payload["items"]
        ]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"judgments": judgments})}}],
                "usage": {"prompt_tokens": 25, "completion_tokens": 10},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        proposals = build_proposals(
            None,
            card_id=uuid4(),
            source_id="src-1",
            source_label="PR #9",
            new_messages=messages,
            settings=settings,
            http_client=client,
            usage_out=usage_total,
            extract_fn=fake_extract,
            embed_fn=lambda claim, **_kw: vec_map[claim],
            find_neighbors=fake_find,
        )

    assert len(judge_calls) == 1
    assert judge_calls[0]["response_format"]["json_schema"]["name"] == "fact_judgment_batch"  # type: ignore[index]
    assert judge_calls[0]["max_tokens"] == 200
    assert judge_calls[0]["reasoning_effort"] == "low"
    assert [(p["claim"], p["judgment"], p.get("targetFactId")) for p in proposals] == [
        ("Alpha", "confirm", "n-alpha"),
        ("Beta", "confirm", "n-beta"),
        ("Gamma", "unrelated", None),
    ]
    assert usage_total == {"prompt_tokens": 25, "completion_tokens": 10, "total_tokens": 35}
