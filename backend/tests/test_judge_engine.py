from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from app.judge.engine import judge_fact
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
    with _mock_groq("not json") as client:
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

    with pytest.raises(RuntimeError, match="JUDGMENT_MODEL"):
        judge_fact(
            claim="New claim",
            author="@maya",
            date="2026-01-14",
            candidates=[_neighbor("fact-1")],
            api_key="groq-key",
            model=None,
        )
