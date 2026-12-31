from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from app.judge.engine import JUDGMENT_SCHEMA, judge_fact
from app.judge.lookup import NeighborFact


def _neighbor(fact_id: str, claim: str = "Use JWTs for auth", similarity: float = 0.85) -> NeighborFact:
    return NeighborFact(
        id=fact_id,
        claim=claim,
        lane="auth",
        author="@dev",
        date=date(2026, 1, 3),
        status="live",
        evidence_quote=claim,
        conflict_group_id=None,
        similarity=similarity,
    )


def _mock_groq(content: str) -> httpx.Client:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_judge_fact_skips_llm_when_no_candidates() -> None:
    called = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError("LLM should not be called when candidates is empty")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = judge_fact(
            claim="Rate limit is 60/min",
            author="@dev",
            date="2026-01-12",
            candidates=[],
            api_key="",
            model=None,
            client=client,
        )

    assert called is False
    assert result.judgment == "unrelated"
    assert result.target_fact_id is None


@pytest.mark.parametrize("kind", ["kill", "confirm", "conflict"])
def test_judge_fact_parses_valid_targeted_judgments(kind: str) -> None:
    payload = json.dumps(
        {
            "judgment": kind,
            "target_fact_id": "fact-1",
            "reason": f"Classified as {kind}.",
        }
    )
    with _mock_groq(payload) as client:
        result = judge_fact(
            claim="Auth uses session cookies, not JWTs",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model="test-model",
            client=client,
        )

    assert result.judgment == kind
    assert result.target_fact_id == "fact-1"
    assert result.reason == f"Classified as {kind}."


def test_judge_fact_parses_unrelated_and_clears_target() -> None:
    payload = json.dumps(
        {
            "judgment": "unrelated",
            "target_fact_id": "fact-1",
            "reason": "Different topic.",
        }
    )
    with _mock_groq(payload) as client:
        result = judge_fact(
            claim="Use Figtree font",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model="test-model",
            client=client,
        )

    assert result.judgment == "unrelated"
    assert result.target_fact_id is None


def test_judge_fact_fails_safe_to_conflict_on_unknown_target() -> None:
    payload = json.dumps(
        {
            "judgment": "kill",
            "target_fact_id": "hallucinated-id",
            "reason": "Replaces old auth rule.",
        }
    )
    with _mock_groq(payload) as client:
        result = judge_fact(
            claim="Auth uses session cookies",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-top", similarity=0.9), _neighbor("fact-2", similarity=0.7)],
            api_key="groq-key",
            model="test-model",
            client=client,
        )

    assert result.judgment == "conflict"
    assert result.target_fact_id == "fact-top"
    assert "unknown target fact" in result.reason.lower()


def test_judge_fact_rejects_malformed_json_and_missing_config() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="invalid judgment JSON"):
            judge_fact(
                claim="New claim",
                author="@maya",
                date="2026-01-14",
                candidates=[_neighbor("fact-1")],
                api_key="groq-key",
                model="test-model",
                client=client,
            )

    assert calls == 2

    with pytest.raises(RuntimeError, match="JUDGMENT_MODEL"):
        judge_fact(
            claim="New claim",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model=None,
        )


def test_judge_fact_sends_temperature_zero_and_strict_schema() -> None:
    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "confirm",
                                    "target_fact_id": "fact-1",
                                    "reason": "Matches existing decision.",
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = judge_fact(
            claim="Use JWTs for auth",
            author="@dev",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model="test-model",
            client=client,
            usage_out=usage_total,
        )

    assert result.judgment == "confirm"
    assert captured_body["temperature"] == 0
    assert captured_body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "fact_judgment",
            "strict": True,
            "schema": JUDGMENT_SCHEMA,
        },
    }
    assert usage_total == {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52}


def test_judge_fact_retries_once_on_schema_mismatch_and_accumulates_usage() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            content = json.dumps({"judgment": "maybe", "target_fact_id": "fact-1", "reason": "bad enum"})
        else:
            content = json.dumps({"judgment": "conflict", "target_fact_id": "fact-1", "reason": "Unclear winner."})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10},
            },
        )

    usage_total: dict[str, int] = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = judge_fact(
            claim="Auth uses cookies",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model="test-model",
            client=client,
            usage_out=usage_total,
        )

    assert calls == 2
    assert result.judgment == "conflict"
    assert result.target_fact_id == "fact-1"
    assert usage_total == {"prompt_tokens": 60, "completion_tokens": 20, "total_tokens": 80}


def test_judge_fact_includes_evidence_quote_and_message_kind_in_prompt() -> None:
    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "conflict",
                                    "target_fact_id": "fact-1",
                                    "reason": "Different scope in review comment.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    neighbor = NeighborFact(
        id="fact-1",
        claim="Use JWTs for auth",
        lane="auth",
        author="@dev",
        date=date(2026, 1, 3),
        status="live",
        evidence_quote="Keep JWTs for mobile clients.",
        conflict_group_id=None,
        similarity=0.85,
        message_kind="issue",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        judge_fact(
            claim="Auth uses session cookies",
            author="@maya",
            date="2026-01-14",
            evidence_quote="Web app uses session cookies only.",
            message_kind="review_comment",
            candidates=[neighbor],
            api_key="groq-key",
            model="test-model",
            client=client,
        )

    messages = captured_body["messages"]
    assert isinstance(messages, list)
    system_prompt = messages[0]["content"]
    assert "evidence_quote" in system_prompt
    assert "message_kind" in system_prompt

    prompt_payload = json.loads(messages[1]["content"])
    assert prompt_payload["new_fact"]["message_kind"] == "review_comment"
    assert prompt_payload["new_fact"]["evidence_quote"] == "Web app uses session cookies only."
    assert prompt_payload["existing_candidates"][0]["message_kind"] == "issue"
    assert prompt_payload["existing_candidates"][0]["evidence_quote"] == "Keep JWTs for mobile clients."


def test_judge_fact_omits_empty_quote_and_defaults_message_kind() -> None:
    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "judgment": "unrelated",
                                    "target_fact_id": None,
                                    "reason": "Different topic.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    neighbor = NeighborFact(
        id="fact-1",
        claim="Use JWTs for auth",
        lane="auth",
        author="@dev",
        date=date(2026, 1, 3),
        status="live",
        evidence_quote="",
        conflict_group_id=None,
        similarity=0.85,
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        judge_fact(
            claim="Use Figtree font",
            author="@maya",
            date="2026-01-14",
            candidates=[neighbor],
            api_key="groq-key",
            model="test-model",
            client=client,
        )

    messages = captured_body["messages"]
    assert isinstance(messages, list)
    prompt_payload = json.loads(messages[1]["content"])
    assert prompt_payload["new_fact"]["message_kind"] == "raw"
    assert "evidence_quote" not in prompt_payload["new_fact"]
    assert prompt_payload["existing_candidates"][0]["message_kind"] == "raw"
    assert "evidence_quote" not in prompt_payload["existing_candidates"][0]
