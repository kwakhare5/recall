from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from app.config import load_settings
from app.extract.client import (
    CandidateFact,
    deduplicate_intra_message_claims,
    extract_facts,
)
from app.ingest.service import StoredMessage


def _msg(
    msg_id: str,
    minutes: int,
    body: str,
    *,
    external_id: str | None = None,
    path: str | None = None,
    diff_hunk: str | None = None,
) -> StoredMessage:
    return StoredMessage(
        id=msg_id,
        source_id="src-1",
        external_message_id=external_id or f"comment:{minutes}",
        author="@dev",
        posted_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes),
        body=body,
        path=path,
        diff_hunk=diff_hunk,
    )


def test_extract_sends_existing_lanes_context_only_and_drops_context_facts() -> None:
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_payload = json.loads(body["messages"][1]["content"])
        payloads.append(user_payload)
        if len(payloads) == 1:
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
                                                "claim": "Use Redis for rate limit",
                                                "lane": "rate limit",
                                                "evidence_quote": "Use Redis for rate limit.",
                                            }
                                        ]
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
                                    "facts": [
                                        {
                                            "source_message_id": "m1",
                                            "claim": "Should be dropped because m1 is context_only",
                                            "lane": "rate limit",
                                            "evidence_quote": "Use Redis for rate limit.",
                                        },
                                        {
                                            "source_message_id": "m2",
                                            "claim": "Drop Redis and use memory",
                                            "lane": "rate limit",
                                            "evidence_quote": "Agreed, drop that and use memory.",
                                        },
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    msgs = [
        _msg("m1", 1, "Use Redis for rate limit."),
        _msg("m2", 2, "Agreed, drop that and use memory."),
    ]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            msgs,
            api_key="key",
            model="m",
            batch_size=1,
            existing_lanes=["Rate Limit", "auth", "auth"],
            context_window=2,
            client=client,
        )

    assert payloads[0]["existing_lanes"] == ["auth", "rate limit"]
    assert "context_only" not in payloads[0]
    assert [m["source_message_id"] for m in payloads[1]["context_only"]] == ["m1"]
    assert [f.source_message_id for f in facts] == ["m1", "m2"]


def test_extract_includes_pr_title_path_and_diff_hunk_tail() -> None:
    captured: list[dict] = []
    long_hunk = "h" * 950 + "TAIL_MARKER"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(json.loads(body["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"facts": []}'}}]})

    msgs = [
        _msg(
            "m-rc",
            1,
            "Rename this flag to --strict.",
            external_id="review_comment:99",
            path="src/cli.py",
            diff_hunk=long_hunk,
        )
    ]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        extract_facts(
            msgs,
            api_key="key",
            model="m",
            source_title="Add strict CLI flag",
            client=client,
        )

    assert captured[0]["source_title"] == "Add strict CLI flag"
    assert captured[0]["messages"][0]["path"] == "src/cli.py"
    assert len(captured[0]["messages"][0]["diff_hunk"]) == 800
    assert captured[0]["messages"][0]["diff_hunk"].endswith("TAIL_MARKER")


def test_deduplicate_intra_message_claims_keeps_verified_and_distinct() -> None:
    items = [
        CandidateFact("m1", "Use Redis for caching", "cache", "@a", "2026-02-01", "bad", None, None, False),
        CandidateFact("m1", "Use Redis for caching!", "cache", "@a", "2026-02-01", "Use Redis.", 0, 10, True),
        CandidateFact("m1", "Use Redis for cache", "cache", "@a", "2026-02-01", "dup", None, None, False),
        CandidateFact("m1", "Use Postgres for storage", "db", "@a", "2026-02-01", "Postgres.", 11, 20, True),
        CandidateFact("m2", "Use Redis for caching", "cache", "@b", "2026-02-02", "Use Redis.", 0, 10, True),
    ]
    deduped = deduplicate_intra_message_claims(items)
    assert len(deduped) == 4
    assert deduped[0].evidence_verified is True
    assert deduped[0].evidence_quote == "Use Redis."
    assert deduped[1].claim == "Use Redis for cache"  # Jaccard 3/5 < 0.85 so kept
    assert deduped[2].claim == "Use Postgres for storage"
    assert deduped[3].source_message_id == "m2"


def test_extract_one_shot_quote_repair_verifies_or_stays_unverified() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        if "fix one evidence quote" in sys_msg.lower():
            user = json.loads(body["messages"][1]["content"])
            repaired = "Use JWT tokens for mobile auth." if "JWT" in user["claim"] else "Still not verbatim!"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps({"evidence_quote": repaired})}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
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
                                    "facts": [
                                        {
                                            "source_message_id": "m1",
                                            "claim": "Use JWT tokens for mobile",
                                            "lane": "auth",
                                            "evidence_quote": "use jwt tokens for mobile",
                                        },
                                        {
                                            "source_message_id": "m1",
                                            "claim": "Timeout is 10s",
                                            "lane": "timeout",
                                            "evidence_quote": "timeout = 10",
                                        },
                                    ]
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    msgs = [_msg("m1", 1, "Decision: Use JWT tokens for mobile auth. Set timeout to 10 seconds.")]
    usage: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            msgs,
            api_key="key",
            model="m",
            repair_quotes=True,
            client=client,
            usage_out=usage,
        )

    assert calls == 3  # 1 extract + 2 one-shot repairs
    assert facts[0].evidence_verified is True
    assert facts[0].evidence_start == 10
    assert facts[0].evidence_end == 41
    assert facts[1].evidence_verified is False
    assert facts[1].evidence_start is None
    assert usage == {"prompt_tokens": 70, "completion_tokens": 30, "total_tokens": 100}


def test_load_settings_ticket_11_flags(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "e")
    monkeypatch.setenv("EXTRACTION_MODEL", "m")
    monkeypatch.setenv("EXTRACT_CONTEXT_WINDOW", "3")
    monkeypatch.setenv("ENABLE_QUOTE_REPAIR", "true")

    s = load_settings(env_file=None)
    assert s.extract_context_window == 3
    assert s.enable_quote_repair is True
