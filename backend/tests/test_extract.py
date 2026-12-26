from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.extract.client import GROQ_CHAT_URL, extract_facts
from app.extract.verify import verify_evidence_span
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
