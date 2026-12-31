from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.config import load_settings
from app.extract.client import FACT_BATCH_SCHEMA, GROQ_CHAT_URL, extract_facts
from app.extract.verify import verify_evidence_span
from app.groq import groq_chat_json
from app.ingest.service import StoredMessage


def _sample_messages() -> list[StoredMessage]:
    return [
        StoredMessage(
            id="msg-1",
            source_id="src-1",
            external_message_id="comment:1",
            author="@maya",
            posted_at=datetime(2026, 1, 14, 12, 0, tzinfo=timezone.utc),
            body="Let's switch. Auth uses session cookies, not JWTs.",
        ),
        StoredMessage(
            id="msg-2",
            source_id="src-1",
            external_message_id="comment:2",
            author="@dev",
            posted_at=datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc),
            body="Keep rate limit at 60 requests/min per key.",
        ),
    ]


def test_verify_evidence_span_exact_match() -> None:
    body = "Let's switch. Auth uses session cookies, not JWTs."
    quote = "Auth uses session cookies, not JWTs."

    start, end, verified = verify_evidence_span(body, quote)

    assert verified is True
    assert start == 14
    assert end == 14 + len(quote)
    assert body[start:end] == quote


def test_verify_evidence_span_flags_altered_or_empty_quote_unverified() -> None:
    body = "Keep rate limit at 60 requests/min per key."

    assert verify_evidence_span(body, "Keep rate limit at 120 requests/min.") == (None, None, False)
    assert verify_evidence_span(body, "") == (None, None, False)
    assert verify_evidence_span("", "anything") == (None, None, False)


def test_verify_evidence_span_recovers_whitespace_only_differences() -> None:
    body = "Intro.\n\nAuth   uses\r\nsession\tcookies,\n  not JWTs.  Tail."
    quote = "  Auth uses session cookies, not JWTs.  "

    start, end, verified = verify_evidence_span(body, quote)

    assert verified is True
    assert start is not None and end is not None
    matched = body[start:end]
    assert matched == "Auth   uses\r\nsession\tcookies,\n  not JWTs."
    assert " ".join(matched.split()) == " ".join(quote.split())


def test_verify_evidence_span_rejects_whitespace_only_and_case_punct_word_mismatches() -> None:
    body = "Auth uses session cookies, not JWTs."

    assert verify_evidence_span(body, "   ") == (None, None, False)
    assert verify_evidence_span(body, "\n\t") == (None, None, False)
    assert verify_evidence_span(body, "auth uses session cookies, not JWTs.") == (None, None, False)
    assert verify_evidence_span(body, "Auth uses session cookies not JWTs.") == (None, None, False)
    assert verify_evidence_span(body, "Auth uses session cookies, not JWTs!") == (None, None, False)
    assert verify_evidence_span(body, "Auth uses session tokens, not JWTs.") == (None, None, False)


def test_extract_facts_fails_loud_when_model_unset() -> None:
    with pytest.raises(RuntimeError, match="EXTRACTION_MODEL"):
        extract_facts(_sample_messages(), api_key="test-key", model=None)

    with pytest.raises(RuntimeError, match="EXTRACTION_MODEL"):
        extract_facts(_sample_messages(), api_key="test-key", model="   ")


def test_extract_facts_returns_empty_without_http_call_for_no_messages() -> None:
    called = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["count"] += 1
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = extract_facts([], api_key="test-key", model="fake/model", client=client)

    assert result == []
    assert called["count"] == 0


def test_extract_facts_parses_groq_response_and_verifies_spans() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))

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
                                            "source_message_id": "msg-1",
                                            "claim": "Auth uses session cookies, not JWTs",
                                            "lane": "Auth",
                                            "author": "@maya",
                                            "date": "2026-01-14",
                                            "evidence_quote": "Auth uses session cookies, not JWTs.",
                                        },
                                        {
                                            "source_message_id": "msg-2",
                                            "claim": "Rate limit is 120 req/min",
                                            "lane": "rate limit",
                                            "author": "@dev",
                                            "date": "2026-01-15",
                                            "evidence_quote": "rate limit is 120 req/min",  # hallucinated
                                        },
                                        {
                                            "source_message_id": "msg-unknown",
                                            "claim": "Should be ignored",
                                            "lane": "other",
                                            "author": "@ghost",
                                            "date": "2026-01-15",
                                            "evidence_quote": "nope",
                                        },
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            _sample_messages(),
            api_key="gsk-test-key",
            model="test/configured-model",
            client=client,
        )

    assert captured["url"] == GROQ_CHAT_URL
    assert captured["auth"] == "Bearer gsk-test-key"
    assert captured["body"]["model"] == "test/configured-model"
    assert captured["body"]["temperature"] == 0
    assert captured["body"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "fact_batch",
            "strict": True,
            "schema": FACT_BATCH_SCHEMA,
        },
    }

    assert len(facts) == 2

    verified_fact = facts[0]
    assert verified_fact.lane == "auth"
    assert verified_fact.evidence_verified is True
    assert verified_fact.evidence_start == 14
    assert verified_fact.evidence_end == 50

    unverified_fact = facts[1]
    assert unverified_fact.evidence_verified is False
    assert unverified_fact.evidence_start is None
    assert unverified_fact.evidence_end is None


def test_groq_chat_json_falls_back_once_on_400_json_schema_rejection() -> None:
    seen_formats: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_formats.append(body["response_format"])
        if len(seen_formats) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "response_format json_schema is not supported by this model"}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"facts": []}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content, usage = groq_chat_json(
            api_key="key",
            model="custom-model",
            system_prompt="sys",
            user_prompt="user",
            json_schema=FACT_BATCH_SCHEMA,
            schema_name="fact_batch",
            client=client,
        )

    assert content == '{"facts": []}'
    assert usage["total_tokens"] == 16
    assert len(seen_formats) == 2
    assert seen_formats[0]["type"] == "json_schema"
    assert seen_formats[1] == {"type": "json_object"}


def test_groq_chat_json_does_not_fallback_on_unrelated_400() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"message": "invalid model name"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            groq_chat_json(
                api_key="key",
                model="bad-model",
                system_prompt="sys",
                user_prompt="user",
                json_schema=FACT_BATCH_SCHEMA,
                client=client,
            )

    assert calls == 1


def test_groq_chat_json_retries_429_503_and_timeout_with_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.groq.time.sleep", lambda s: sleeps.append(s))

    attempts = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1.5"})
        if attempts == 2:
            return httpx.Response(503)
        if attempts == 3:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content, usage = groq_chat_json(
            api_key="key",
            model="test-model",
            system_prompt="sys",
            user_prompt="user",
            max_retries=3,
            client=client,
        )

    assert content == "{}"
    assert usage == {"prompt_tokens": 3, "completion_tokens": 2}
    assert attempts == 4
    assert sleeps == [1.5, 4.0, 8.0]


def test_extract_facts_retries_once_on_invalid_json_and_accumulates_usage() -> None:
    calls = 0
    valid_payload = json.dumps(
        {
            "facts": [
                {
                    "source_message_id": "msg-1",
                    "claim": "Auth uses session cookies, not JWTs",
                    "lane": "auth",
                    "author": "@maya",
                    "date": "2026-01-14",
                    "evidence_quote": "Auth uses session cookies, not JWTs.",
                }
            ]
        }
    )

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        content = "{not valid json" if calls == 1 else valid_payload
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 25},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            _sample_messages(),
            api_key="gsk-test-key",
            model="test/model",
            client=client,
            usage_out=usage_total,
        )

    assert calls == 2
    assert len(facts) == 1
    assert facts[0].evidence_verified is True
    assert usage_total == {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250}


def test_extract_facts_raises_after_single_invalid_json_retry() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "still broken"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="invalid fact JSON"):
            extract_facts(
                _sample_messages(),
                api_key="gsk-test-key",
                model="test/model",
                client=client,
                usage_out=usage_total,
            )

    assert calls == 2
    assert usage_total == {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}


def test_groq_chat_json_parses_http_date_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.groq.time.sleep", sleeps.append)

    attempts = 0
    retry_at = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=5), usegmt=True)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": retry_at})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content, _ = groq_chat_json(
            api_key="key",
            model="test-model",
            system_prompt="sys",
            user_prompt="user",
            max_retries=2,
            client=client,
        )

    assert content == "{}"
    assert attempts == 2
    assert len(sleeps) == 1
    assert 0.0 <= sleeps[0] <= 5.5


def test_load_settings_default_and_custom_extract_batch_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/db")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-test")
    monkeypatch.setenv("EXTRACTION_MODEL", "extract-model")
    monkeypatch.delenv("EXTRACTION_BATCH_SIZE", raising=False)

    assert load_settings(env_file=None).extract_batch_size == 2

    monkeypatch.setenv("EXTRACTION_BATCH_SIZE", "4")
    assert load_settings(env_file=None).extract_batch_size == 4


@pytest.mark.parametrize("raw", ["0", "-2", "abc", ""])
def test_load_settings_rejects_invalid_extract_batch_size(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/db")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-test")
    monkeypatch.setenv("EXTRACTION_MODEL", "extract-model")
    monkeypatch.setenv("EXTRACTION_BATCH_SIZE", raw)

    with pytest.raises(RuntimeError, match="EXTRACTION_BATCH_SIZE"):
        load_settings(env_file=None)


@pytest.mark.parametrize("bad_size", [0, -1])
def test_extract_facts_rejects_non_positive_batch_size(bad_size: int) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        extract_facts(_sample_messages(), api_key="test-key", model="test/model", batch_size=bad_size)


def test_extract_facts_chunks_chronologically_preserves_bots_and_accumulates_usage() -> None:
    t1 = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 11, 12, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 1, 12, 12, 0, tzinfo=timezone.utc)
    # Intentionally unsorted; two messages share t2 and must tie-break on external_message_id.
    messages = [
        StoredMessage(
            id="msg-5",
            source_id="src-1",
            external_message_id="comment:5",
            author="@eve",
            posted_at=t3,
            body="Final decision: keep retries at 3.",
        ),
        StoredMessage(
            id="msg-3",
            source_id="src-1",
            external_message_id="comment:3",
            author="reviewer[bot]",
            posted_at=t2,
            body="Bot review: timeout should be 10s.",
        ),
        StoredMessage(
            id="msg-1",
            source_id="src-1",
            external_message_id="comment:1",
            author="@alice",
            posted_at=t1,
            body="Use Redis for rate limits.",
        ),
        StoredMessage(
            id="msg-4",
            source_id="src-1",
            external_message_id="comment:4",
            author="@dave",
            posted_at=t2,
            body="Agreed on 10s timeout for API calls.",
        ),
        StoredMessage(
            id="msg-2",
            source_id="src-1",
            external_message_id="comment:2",
            author="@bob",
            posted_at=t1 + timedelta(hours=1),
            body="Limit is 60 req/min.",
        ),
    ]

    chunk_ids: list[list[str]] = []
    chunk_authors: list[list[str]] = []
    responses = [
        {
            "facts": [
                {
                    "source_message_id": "msg-1",
                    "claim": "Rate limits use Redis",
                    "lane": "rate limit",
                    "author": "@alice",
                    "date": "2026-01-10",
                    "evidence_quote": "Use Redis for rate limits.",
                },
                {
                    # Quote belongs to msg-1, not msg-2 -> must fail strict per-message verification.
                    "source_message_id": "msg-2",
                    "claim": "Wrong source quote",
                    "lane": "rate limit",
                    "author": "@bob",
                    "date": "2026-01-10",
                    "evidence_quote": "Use Redis for rate limits.",
                },
            ]
        },
        {
            "facts": [
                {
                    "source_message_id": "msg-3",
                    "claim": "Timeout should be 10s",
                    "lane": "timeout",
                    "author": "reviewer[bot]",
                    "date": "2026-01-11",
                    "evidence_quote": "timeout should be 10s.",
                },
                {
                    # Cross-chunk message ID must be skipped.
                    "source_message_id": "msg-1",
                    "claim": "Cross chunk leak",
                    "lane": "other",
                    "author": "@alice",
                    "date": "2026-01-10",
                    "evidence_quote": "Use Redis for rate limits.",
                },
            ]
        },
        {
            "facts": [
                {
                    "source_message_id": "msg-5",
                    "claim": "Keep retries at 3",
                    "lane": "retries",
                    "author": "@eve",
                    "date": "2026-01-12",
                    "evidence_quote": "keep retries at 3.",
                }
            ]
        },
    ]
    usages = [
        {"prompt_tokens": 10, "completion_tokens": 5},
        {"prompt_tokens": 20, "completion_tokens": 6},
        {"prompt_tokens": 30, "completion_tokens": 7},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        idx = len(chunk_ids)
        body = json.loads(request.content.decode("utf-8"))
        user_payload = json.loads(body["messages"][1]["content"])
        chunk_ids.append([m["source_message_id"] for m in user_payload["messages"]])
        chunk_authors.append([m["author"] for m in user_payload["messages"]])
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(responses[idx])}}],
                "usage": usages[idx],
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            messages,
            api_key="test-key",
            model="test/model",
            batch_size=2,
            client=client,
            usage_out=usage_total,
        )

    assert chunk_ids == [["msg-1", "msg-2"], ["msg-3", "msg-4"], ["msg-5"]]
    assert chunk_authors[1] == ["reviewer[bot]", "@dave"]
    assert usage_total == {"prompt_tokens": 60, "completion_tokens": 18, "total_tokens": 78}
    assert [f.source_message_id for f in facts] == ["msg-1", "msg-2", "msg-3", "msg-5"]
    assert facts[0].evidence_verified is True
    assert facts[1].evidence_verified is False
    assert facts[1].evidence_start is None and facts[1].evidence_end is None
    assert facts[2].author == "reviewer[bot]"
    assert facts[2].evidence_verified is True
    assert facts[3].evidence_verified is True


def test_extract_facts_calls_before_call_per_chunk_and_retry() -> None:
    base_time = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
    messages = [
        StoredMessage(id=f"m-{i}", source_id="src-1", external_message_id=f"comment:{i}", author="@a", posted_at=base_time + timedelta(minutes=i), body=f"body {i}")
        for i in range(1, 4)
    ]
    events: list[str] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        events.append("http")
        if len([e for e in events if e == "http"]) == 1:
            return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"facts": []})}}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        facts = extract_facts(
            messages,
            api_key="test-key",
            model="test/model",
            batch_size=2,
            client=client,
            before_call=lambda: events.append("pace"),
        )

    assert facts == []
    assert events == ["pace", "http", "pace", "http", "pace", "http"]
