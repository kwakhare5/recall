from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.extract.client import CandidateFact
from app.ingest.github import GitHubThread, IngestedMessage
from app.judge.engine import JudgmentResult

from eval.answer_key import draft_answer_key, load_verified_dataset, validate_answer_key
from eval.fetch_threads import freeze_threads
from eval.runner import InMemoryFactStore, replay_thread_recall, run_baseline_single_shot
from eval.schemas import AnswerKey, FixtureMessage, GoldFact, PredictedFact, ThreadFixture
from eval.scorer import format_summary_markdown, score_setup, write_reports


def _sample_fixture() -> ThreadFixture:
    return ThreadFixture(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        repo="acme/api",
        kind="github_issue",
        title="Auth approach",
        author="@maya",
        date="2026-01-01",
        messages=[
            FixtureMessage(
                external_message_id="issue:1",
                author="@maya",
                posted_at="2026-01-01T10:00:00+00:00",
                body="Let's use JWTs for auth.",
            ),
            FixtureMessage(
                external_message_id="comment:2",
                author="@maya",
                posted_at="2026-01-05T10:00:00+00:00",
                body="Update: switch from JWTs to session cookies.",
            ),
            FixtureMessage(
                external_message_id="comment:3",
                author="@dev",
                posted_at="2026-01-06T10:00:00+00:00",
                body="Rate limit is 60 req/min per key.",
            ),
        ],
    )


def test_freeze_threads_serializes_chronologically_and_skips_existing(tmp_path: Path) -> None:
    calls = 0

    def fake_fetcher(url: str, *, github_token=None, client=None) -> GitHubThread:
        nonlocal calls
        calls += 1
        return GitHubThread(
            kind="github_issue",
            url=url,
            title="Auth approach",
            author="@maya",
            date=date(2026, 1, 1),
            body="body",
            messages=[
                IngestedMessage(
                    external_message_id="comment:2",
                    author="@dev",
                    posted_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
                    body="Second",
                ),
                IngestedMessage(
                    external_message_id="issue:1",
                    author="@maya",
                    posted_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    body="First",
                ),
            ],
        )

    urls = ["https://github.com/acme/api/issues/1"]
    first = freeze_threads(urls, output_dir=tmp_path, fetcher=fake_fetcher)
    assert first == {"saved": ["acme__api__issue-1"], "skipped": []}
    assert calls == 1

    saved = ThreadFixture.model_validate_json((tmp_path / "acme__api__issue-1.json").read_text(encoding="utf-8"))
    assert [m.external_message_id for m in saved.messages] == ["issue:1", "comment:2"]

    second = freeze_threads(urls, output_dir=tmp_path, fetcher=fake_fetcher)
    assert second == {"saved": [], "skipped": ["acme__api__issue-1"]}
    assert calls == 1


def test_validate_answer_key_catches_integrity_errors_and_gates_drafts(tmp_path: Path) -> None:
    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()
    bad_key = AnswerKey(
        slug=fixture.slug,
        url=fixture.url,
        review_status="draft",
        facts=[
            GoldFact(
                id="g1",
                source_message_id="comment:missing",
                claim="Unknown source",
                lane="auth",
                status="dead",
                killed_by_id=None,
            ),
            GoldFact(
                id="g2",
                source_message_id="comment:3",
                claim="Conflict missing group",
                lane="rate limit",
                status="conflict",
            ),
        ],
    )
    errors = validate_answer_key(bad_key, fixture)
    assert any("unknown source_message_id" in e for e in errors)
    assert any("missing killed_by_id" in e for e in errors)
    assert any("missing conflict_group_id" in e for e in errors)

    threads_dir = tmp_path / "threads"
    labels_dir = tmp_path / "labels"
    threads_dir.mkdir()
    labels_dir.mkdir()
    (threads_dir / f"{fixture.slug}.json").write_text(fixture.model_dump_json(), encoding="utf-8")
    draft = draft_answer_key(
        fixture,
        api_key="fake",
        model="fake-model",
        extractor=lambda msgs, **_: [
            CandidateFact(
                source_message_id="issue:1",
                claim="Use JWTs for auth",
                lane="auth",
                author="@maya",
                date="2026-01-01",
                evidence_quote="use JWTs for auth",
                evidence_start=6,
                evidence_end=23,
                evidence_verified=True,
            )
        ],
    )
    assert draft.review_status == "draft"
    assert draft.facts[0].evidence_verified is True
    (labels_dir / f"{fixture.slug}.json").write_text(draft.model_dump_json(), encoding="utf-8")

    pairs_default, counts = load_verified_dataset(threads_dir=threads_dir, labels_dir=labels_dir)
    assert pairs_default == []
    assert counts == {"verified": 0, "draft": 1, "invalid": 0}

    pairs_with_drafts, _ = load_verified_dataset(
        threads_dir=threads_dir, labels_dir=labels_dir, include_drafts=True
    )
    assert len(pairs_with_drafts) == 1


def test_in_memory_store_and_chronological_replay_kill() -> None:
    store = InMemoryFactStore()
    store.add(
        PredictedFact(
            id="p1",
            source_message_id="issue:1",
            claim="Use JWTs",
            lane="auth",
            author="@maya",
            date="2026-01-01",
            status="live",
            evidence_verified=True,
        ),
        [1.0, 0.0],
    )
    neighbors = store.find_candidates([0.9, 0.1], top_k=5, min_similarity=0.5)
    assert [n.id for n in neighbors] == ["p1"]

    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()

    def fake_extract(messages, **_):
        msg = messages[0]
        if msg.id == "issue:1":
            return [CandidateFact("issue:1", "Use JWTs for auth", "auth", "@maya", "2026-01-01", "use JWTs for auth", 6, 23, True)]
        if msg.id == "comment:2":
            return [CandidateFact("comment:2", "Use session cookies for auth", "auth", "@maya", "2026-01-05", "session cookies", 24, 39, True)]
        return [CandidateFact("comment:3", "Rate limit is 60 req/min", "rate limit", "@dev", "2026-01-06", "60 req/min", 14, 24, True)]

    def fake_embed(text: str, **_):
        return [1.0, 0.0] if "auth" in text.lower() or "jwt" in text.lower() or "cookie" in text.lower() else [0.0, 1.0]

    def fake_judge(*, claim: str, candidates, **_):
        if "session cookies" in claim.lower() and candidates:
            return JudgmentResult(judgment="kill", target_fact_id=candidates[0].id, reason="Explicit switch.")
        return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="New topic.")

    pred = replay_thread_recall(
        fixture,
        groq_api_key="k",
        gemini_api_key="k",
        extraction_model="fake",
        extract_batch_size=1,
        extract_fn=fake_extract,
        embed_fn=fake_embed,
        judge_fn=fake_judge,
    )
    by_msg = {f.source_message_id: f for f in pred.facts}
    assert by_msg["issue:1"].status == "dead"
    assert by_msg["issue:1"].killed_by_fact_id == by_msg["comment:2"].id
    assert by_msg["comment:2"].status == "live"
    assert by_msg["comment:3"].status == "live"

    skipped = run_baseline_single_shot(fixture, setup_name="frontier", api_key=None, model=None)
    assert skipped.error is not None
    assert "Skipped" in skipped.error


def test_scorer_computes_wrong_kills_conflicts_and_writes_reports(tmp_path: Path) -> None:
    answer_key = AnswerKey(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        review_status="verified",
        facts=[
            GoldFact(id="g1", source_message_id="m1", claim="Rate limit is 60 req/min", lane="rate limit", status="live"),
            GoldFact(id="g2", source_message_id="m2", claim="Auth uses session cookies", lane="auth", status="live"),
            GoldFact(id="g3", source_message_id="m3", claim="Deploy on Friday", lane="deploy", status="conflict", conflict_group_id="c1"),
            GoldFact(id="g4", source_message_id="m4", claim="Freeze deploys until Monday", lane="deploy", status="conflict", conflict_group_id="c1"),
        ],
    )
    from eval.schemas import ThreadPrediction

    pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="recall",
        model="fake",
        latency_s=1.2,
        prompt_tokens=100,
        completion_tokens=40,
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Rate limit 60 req/min", lane="rate limit", author="@a", date="2026-01-01", status="live", evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m2", claim="Auth uses session cookies", lane="auth", author="@b", date="2026-01-02", status="dead", evidence_verified=False, judgment_reason="Bad guess"),
            PredictedFact(id="p3", source_message_id="m3", claim="Deploy on Friday", lane="deploy", author="@c", date="2026-01-03", status="conflict", conflict_group_id="pred-c1", evidence_verified=True),
            PredictedFact(id="p4", source_message_id="m4", claim="Freeze deploys until Monday", lane="deploy", author="@d", date="2026-01-04", status="conflict", conflict_group_id="pred-c1", evidence_verified=True),
        ],
    )
    score = score_setup("recall", [answer_key], [pred])
    assert score.gold_live_total == 2
    assert score.live_facts_kept == 1
    assert score.live_facts_wrongly_killed == 1
    assert score.conflicts_caught == 1
    assert score.unverified_evidence_count == 1
    assert any(f.kind == "wrong_kill" for f in score.failures)

    summary_md, failures_md = write_reports([score], run_id="unit-test", results_dir=tmp_path)
    assert "recall" in summary_md.read_text(encoding="utf-8")
    assert "wrong_kill" in failures_md.read_text(encoding="utf-8")
    assert "50%" in format_summary_markdown([score])


def test_embedding_matcher_caches_and_matches_paraphrases() -> None:
    from eval.scorer import make_embedding_matcher, token_overlap_matcher

    vectors = {
        "Switch auth to session cookies": [1.0, 0.0],
        "Sessions replace JWT authentication": [0.92, 0.39],
        "Deployments are frozen until Monday": [0.0, 1.0],
    }
    calls: list[str] = []

    def fake_embed(text: str) -> list[float]:
        calls.append(text)
        return vectors[text]

    # Token overlap misses the paraphrase
    assert not token_overlap_matcher(
        "Switch auth to session cookies",
        "Sessions replace JWT authentication",
    )

    matcher = make_embedding_matcher(fake_embed, min_similarity=0.8)
    assert matcher("Switch auth to session cookies", "Sessions replace JWT authentication")
    assert matcher("Switch auth to session cookies", "Sessions replace JWT authentication")
    assert not matcher("Switch auth to session cookies", "Deployments are frozen until Monday")
    # Each unique claim embedded only once
    assert calls.count("Switch auth to session cookies") == 1
    assert calls.count("Sessions replace JWT authentication") == 1
    assert calls.count("Deployments are frozen until Monday") == 1


def test_conflict_only_predictor_cannot_inflate_live_kept() -> None:
    from eval.schemas import ThreadPrediction

    answer_key = AnswerKey(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        review_status="verified",
        facts=[
            GoldFact(id="g1", source_message_id="m1", claim="Rate limit is 60 req/min", lane="rate limit", status="live"),
            GoldFact(id="g2", source_message_id="m2", claim="Auth uses session cookies", lane="auth", status="live"),
        ],
    )
    pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="overflagger",
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Rate limit is 60 req/min", lane="rate limit", author="@a", date="2026-01-01", status="conflict", evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m2", claim="Auth uses session cookies", lane="auth", author="@b", date="2026-01-02", status="conflict", evidence_verified=True),
        ],
    )

    score = score_setup("overflagger", [answer_key], [pred])
    assert score.gold_live_total == 2
    assert score.gold_live_matched == 2
    assert score.live_facts_kept == 0
    assert score.live_kept_rate == 0.0
    assert score.live_kept_matched_rate == 0.0
    assert score.live_facts_flagged_conflict == 2
    assert score.false_conflicts == 2
    assert score.false_conflict_rate == 1.0
    assert sum(1 for f in score.failures if f.kind == "live_flagged_conflict") == 2


def test_conflict_group_requires_conflict_status_on_all_members() -> None:
    from eval.schemas import ThreadPrediction

    answer_key = AnswerKey(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        review_status="verified",
        facts=[
            GoldFact(id="g1", source_message_id="m1", claim="Deploy on Friday", lane="deploy", status="conflict", conflict_group_id="c1"),
            GoldFact(id="g2", source_message_id="m2", claim="Freeze deploys until Monday", lane="deploy", status="conflict", conflict_group_id="c1"),
        ],
    )
    pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="naive",
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Deploy on Friday", lane="deploy", author="@a", date="2026-01-01", status="live", evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m2", claim="Freeze deploys until Monday", lane="deploy", author="@b", date="2026-01-02", status="live", evidence_verified=True),
        ],
    )

    score = score_setup("naive", [answer_key], [pred])
    assert score.gold_conflict_groups == 1
    assert score.conflicts_caught == 0
    assert any(f.kind == "missed_conflict" for f in score.failures)


def test_scorer_splits_extraction_from_judgment_metrics() -> None:
    from eval.schemas import ThreadPrediction

    answer_key = AnswerKey(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        review_status="verified",
        facts=[
            GoldFact(id="g1", source_message_id="m1", claim="Rate limit is 60 req/min", lane="rate limit", status="live"),
            GoldFact(id="g2", source_message_id="m2", claim="Auth uses session cookies", lane="auth", status="live"),
            GoldFact(id="g3", source_message_id="m3", claim="Auth uses JWT tokens", lane="auth", status="dead", killed_by_id="g2"),
            GoldFact(id="g4", source_message_id="m4", claim="Deploy on Friday", lane="deploy", status="conflict", conflict_group_id="c1"),
            GoldFact(id="g5", source_message_id="m5", claim="Freeze deploys until Monday", lane="deploy", status="conflict", conflict_group_id="c1"),
        ],
    )
    pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="recall",
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Rate limit is 60 req/min", lane="rate limit", author="@a", date="2026-01-01", status="live", evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m3", claim="Auth uses JWT tokens", lane="auth", author="@b", date="2026-01-02", status="live", evidence_verified=True),
            PredictedFact(id="p3", source_message_id="m4", claim="Deploy on Friday", lane="deploy", author="@c", date="2026-01-03", status="conflict", conflict_group_id="pred-c1", evidence_verified=True),
            PredictedFact(id="p4", source_message_id="m5", claim="Freeze deploys until Monday", lane="deploy", author="@d", date="2026-01-04", status="conflict", conflict_group_id="pred-c1", evidence_verified=True),
            PredictedFact(id="p5", source_message_id="m6", claim="Extra noise fact from unrelated chatter", lane="misc", author="@e", date="2026-01-05", status="live", evidence_verified=True),
        ],
    )

    score = score_setup("recall", [answer_key], [pred])
    assert score.gold_total == 5
    assert score.gold_claims_matched == 4
    assert score.missed_extractions == 1
    assert score.extra_predicted_facts == 1
    assert score.gold_live_total == 2
    assert score.gold_live_matched == 1
    assert score.live_facts_kept == 1
    assert score.live_kept_rate == 0.5
    assert score.live_kept_matched_rate == 1.0
    assert score.gold_dead_total == 1
    assert score.gold_dead_matched == 1
    assert score.dead_facts_caught == 0
    assert score.dead_caught_rate == 0.0
    assert score.dead_caught_matched_rate == 0.0
    assert score.conflicts_caught == 1
    assert score.false_conflicts == 0


def test_evidence_failure_reason_classification_and_baseline_verification() -> None:
    import httpx
    from eval.schemas import ThreadPrediction
    from eval.scorer import classify_evidence_failure

    fixture = ThreadFixture(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        repo="acme/api",
        kind="github_issue",
        title="Auth",
        author="@maya",
        date="2026-01-01",
        messages=[
            FixtureMessage(
                external_message_id="m1",
                author="@maya",
                posted_at="2026-01-01T10:00:00+00:00",
                body="Use session cookies\nfor auth.",
            ),
            FixtureMessage(
                external_message_id="m2",
                author="@dev",
                posted_at="2026-01-02T10:00:00+00:00",
                body="Rate limit is 60 req/min.",
            ),
        ],
    )
    bodies = {m.external_message_id: m.body for m in fixture.messages}

    assert classify_evidence_failure("Use session cookies\nfor auth.", "m1", bodies) is None
    assert classify_evidence_failure("", "m1", bodies) == "empty"
    assert classify_evidence_failure("   ", "m1", bodies) == "empty"
    assert classify_evidence_failure("Use session cookies for auth.", "m1", bodies) is None
    assert classify_evidence_failure("Rate limit is 60 req/min.", "m1", bodies) == "wrong_message"
    assert classify_evidence_failure("Use session cookies for login.", "m1", bodies) == "altered"

    answer_key = AnswerKey(slug=fixture.slug, url=fixture.url, review_status="verified", facts=[])
    pred = ThreadPrediction(
        slug=fixture.slug,
        setup="cheap",
        facts=[
            PredictedFact(id="p0", source_message_id="m1", claim="Exact", lane="auth", author="@maya", date="2026-01-01", status="live", evidence_quote="Use session cookies\nfor auth.", evidence_verified=False),
            PredictedFact(id="p1", source_message_id="m1", claim="Empty", lane="auth", author="@maya", date="2026-01-01", status="live", evidence_quote="", evidence_verified=False),
            PredictedFact(id="p2", source_message_id="m1", claim="WS", lane="auth", author="@maya", date="2026-01-01", status="live", evidence_quote="Use session cookies for auth.", evidence_verified=False),
            PredictedFact(id="p3", source_message_id="m1", claim="Wrong msg", lane="rate", author="@dev", date="2026-01-02", status="live", evidence_quote="Rate limit is 60 req/min.", evidence_verified=False),
            PredictedFact(id="p4", source_message_id="m1", claim="Altered", lane="auth", author="@maya", date="2026-01-01", status="live", evidence_quote="Use session cookies for login.", evidence_verified=False),
        ],
    )
    score = score_setup("cheap", [answer_key], [pred], fixtures=[fixture])
    assert score.unverified_evidence_count == 3
    assert score.evidence_failure_counts == {
        "empty": 1,
        "wrong_message": 1,
        "altered": 1,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "facts": [
                                    {
                                        "source_message_id": "m1",
                                        "claim": "Use session cookies",
                                        "lane": "auth",
                                        "author": "@maya",
                                        "date": "2026-01-01",
                                        "status": "live",
                                        "evidence_quote": "Use session cookies\nfor auth.",
                                    },
                                    {
                                        "source_message_id": "m2",
                                        "claim": "Rate limit is 60 req/min",
                                        "lane": "rate limit",
                                        "author": "@dev",
                                        "date": "2026-01-02",
                                        "status": "live",
                                        "evidence_quote": "60 requests per minute",
                                    },
                                ]
                            }
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 45},
        }
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        baseline = run_baseline_single_shot(
            fixture,
            setup_name="cheap",
            api_key="test-key",
            model="test-model",
            client=client,
        )

    assert len(baseline.facts) == 2
    assert baseline.facts[0].evidence_verified is True
    assert baseline.facts[1].evidence_verified is False
    assert baseline.prompt_tokens == 120
    assert baseline.completion_tokens == 45


def test_replay_thread_recall_accumulates_tokens_and_embeds_batch_in_order() -> None:
    import threading

    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    second_arrived = threading.Event()
    judge_order: list[str] = []

    def fake_extract(messages, *, api_key, model, usage_out=None):
        if usage_out is not None:
            usage_out["prompt_tokens"] = usage_out.get("prompt_tokens", 0) + 100
            usage_out["completion_tokens"] = usage_out.get("completion_tokens", 0) + 25
        # Return out of chronological order.
        return [
            CandidateFact("comment:3", "Rate limit is 60 req/min", "rate limit", "@dev", "2026-01-06", "60 req/min", 14, 24, True),
            CandidateFact("comment:2", "Use session cookies for auth", "auth", "@maya", "2026-01-05", "session cookies", 24, 39, True),
            CandidateFact("issue:1", "Use JWTs for auth", "auth", "@maya", "2026-01-01", "use JWTs for auth", 6, 23, True),
        ]

    vectors = {
        "Use JWTs for auth": [1.0, 0.0],
        "Use session cookies for auth": [1.0, 0.0],
        "Rate limit is 60 req/min": [0.0, 1.0],
    }

    def fake_embed(text: str, **_):
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            if in_flight > max_in_flight:
                max_in_flight = in_flight
            if in_flight >= 2:
                second_arrived.set()
        try:
            second_arrived.wait(timeout=2.0)
            return vectors[text]
        finally:
            with lock:
                in_flight -= 1

    def fake_judge(
        *,
        claim: str,
        author: str,
        date: str,
        candidates,
        api_key: str,
        model: str,
        evidence_quote: str = "",
        message_kind: str = "raw",
        usage_out=None,
    ):
        judge_order.append(claim)
        if usage_out is not None and candidates:
            usage_out["prompt_tokens"] = usage_out.get("prompt_tokens", 0) + 40
            usage_out["completion_tokens"] = usage_out.get("completion_tokens", 0) + 10
        if "session cookies" in claim.lower() and candidates:
            return JudgmentResult(judgment="kill", target_fact_id=candidates[0].id, reason="Explicit switch.")
        return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="New topic.")

    pred = replay_thread_recall(
        fixture,
        groq_api_key="k",
        gemini_api_key="k",
        extraction_model="fake-extract",
        judgment_model="fake-judge",
        extract_batch_size=3,
        extract_fn=fake_extract,
        embed_fn=fake_embed,
        judge_fn=fake_judge,
    )

    assert pred.error is None
    assert 2 <= max_in_flight <= 4
    assert set(judge_order) == {
        "Use JWTs for auth",
        "Use session cookies for auth",
        "Rate limit is 60 req/min",
    }
    assert judge_order.index("Use JWTs for auth") < judge_order.index("Use session cookies for auth")
    assert pred.prompt_tokens == 140
    assert pred.completion_tokens == 35
    by_msg = {f.source_message_id: f for f in pred.facts}
    assert by_msg["issue:1"].status == "dead"
    assert by_msg["issue:1"].killed_by_fact_id == by_msg["comment:2"].id
    assert by_msg["comment:2"].status == "live"
    assert by_msg["comment:3"].status == "live"


def test_replay_thread_recall_supports_fakes_without_usage_out_and_records_errors() -> None:
    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()

    def minimal_extract(messages, *, api_key, model, usage_out=None):
        msg = messages[0]
        return [
            CandidateFact(
                msg.id,
                f"Claim {msg.id}",
                "auth",
                msg.author,
                "2026-01-01",
                msg.body,
                0,
                len(msg.body),
                True,
            )
        ]

    def minimal_judge(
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
        return JudgmentResult(judgment="unrelated", target_fact_id=None, reason="ok")

    pred_ok = replay_thread_recall(
        fixture,
        groq_api_key="k",
        gemini_api_key="k",
        extraction_model="fake",
        extract_batch_size=1,
        extract_fn=minimal_extract,
        embed_fn=lambda *_, **__: [1.0, 0.0],
        judge_fn=minimal_judge,
    )
    assert pred_ok.error is None
    assert pred_ok.prompt_tokens == 0
    assert pred_ok.completion_tokens == 0
    assert len(pred_ok.facts) == 3

    def failing_extract(messages, *, api_key, model, usage_out=None):
        if usage_out is not None:
            usage_out["prompt_tokens"] = 55
            usage_out["completion_tokens"] = 12
        if messages[0].id == "comment:2":
            raise RuntimeError("boom on second message")
        return [
            CandidateFact(
                messages[0].id,
                "Claim 1",
                "auth",
                "@maya",
                "2026-01-01",
                messages[0].body,
                0,
                len(messages[0].body),
                True,
            )
        ]

    pred_err = replay_thread_recall(
        fixture,
        groq_api_key="k",
        gemini_api_key="k",
        extraction_model="fake",
        extract_batch_size=1,
        extract_fn=failing_extract,
        embed_fn=lambda *_, **__: [1.0, 0.0],
        judge_fn=minimal_judge,
    )
    assert pred_err.error == "RuntimeError: boom on second message"
    assert pred_err.prompt_tokens == 110
    assert pred_err.completion_tokens == 24
    assert len(pred_err.facts) == 1


def test_in_memory_store_promotes_orphan_conflict_on_kill() -> None:
    store = InMemoryFactStore()
    store.add(
        PredictedFact(
            id="p1",
            source_message_id="m1",
            claim="Option A",
            lane="cache",
            author="@a",
            date="2026-01-01",
            status="conflict",
            conflict_group_id="c1",
            evidence_verified=True,
        ),
        [1.0, 0.0],
    )
    store.add(
        PredictedFact(
            id="p2",
            source_message_id="m2",
            claim="Option B",
            lane="cache",
            author="@b",
            date="2026-01-02",
            status="conflict",
            conflict_group_id="c1",
            evidence_verified=True,
        ),
        [1.0, 0.0],
    )
    store.apply_kill("p1", "p3")
    p1 = store.get("p1")
    p2 = store.get("p2")
    assert p1 is not None and p1.status == "dead" and p1.conflict_group_id is None
    assert p2 is not None and p2.status == "live" and p2.conflict_group_id is None


def test_run_baseline_single_shot_captures_http_and_json_errors() -> None:
    import httpx

    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()

    def http_error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "server down"}})

    with httpx.Client(transport=httpx.MockTransport(http_error_handler)) as client:
        pred_http = run_baseline_single_shot(
            fixture,
            setup_name="frontier",
            api_key="test-key",
            model="test-model",
            client=client,
        )
    assert pred_http.error is not None
    assert "HTTPStatusError" in pred_http.error
    assert pred_http.facts == []

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not valid json"}}]},
        )

    with httpx.Client(transport=httpx.MockTransport(bad_json_handler)) as client:
        pred_json = run_baseline_single_shot(
            fixture,
            setup_name="frontier",
            api_key="test-key",
            model="test-model",
            client=client,
        )
    assert pred_json.error is not None
    assert "JSONDecodeError" in pred_json.error
    assert pred_json.facts == []


def test_scorer_evidence_failure_reasons_exclude_whitespace_only() -> None:
    from eval.scorer import EVIDENCE_FAILURE_REASONS, format_summary_markdown, score_setup

    assert EVIDENCE_FAILURE_REASONS == ("empty", "wrong_message", "altered")
    score = score_setup("recall", [], [])
    md = format_summary_markdown([score])
    assert "(empty / wrong msg / altered)" in md
    assert "whitespace_only" not in md


def test_in_memory_store_derives_message_kind() -> None:
    store = InMemoryFactStore()
    samples = [
        ("p1", "issue:1", "issue"),
        ("p2", "comment:2", "comment"),
        ("p3", "review:3", "review"),
        ("p4", "review_comment:4", "review_comment"),
        ("p5", "custom:5", "raw"),
    ]
    for fid, msg_id, _ in samples:
        store.add(
            PredictedFact(
                id=fid,
                source_message_id=msg_id,
                claim=f"Claim {fid}",
                lane="general",
                author="@a",
                date="2026-01-01",
                status="live",
                evidence_verified=True,
            ),
            [1.0, 0.0],
        )

    neighbors = store.find_candidates([1.0, 0.0], top_k=10, min_similarity=0.5)
    by_id = {n.id: n.message_kind for n in neighbors}
    assert by_id == {fid: expected for fid, _, expected in samples}


def test_hungarian_matching_beats_greedy_ordering() -> None:
    from eval.scorer import make_embedding_matcher, match_predictions_to_gold

    # Gold facts share source_message_id "m1".
    # Greedy order would match g1 -> p1 (leaving g2 unmatched because p2 only matches g1).
    # Hungarian finds g1 -> p2 and g2 -> p1, matching both.
    golds = [
        GoldFact(id="g1", source_message_id="m1", claim="g1", lane="auth", status="live"),
        GoldFact(id="g2", source_message_id="m1", claim="g2", lane="auth", status="live"),
    ]
    preds = [
        PredictedFact(id="p1", source_message_id="m1", claim="p1", lane="auth", author="@a", date="2026-01-01", status="live", evidence_verified=True),
        PredictedFact(id="p2", source_message_id="m1", claim="p2", lane="auth", author="@a", date="2026-01-01", status="live", evidence_verified=True),
    ]

    allowed = {("g1", "p1"), ("g1", "p2"), ("g2", "p1")}
    bool_matches = match_predictions_to_gold(
        golds,
        preds,
        matcher=lambda g, p: (g, p) in allowed,
    )
    assert bool_matches["g1"] is not None and bool_matches["g1"].id == "p2"
    assert bool_matches["g2"] is not None and bool_matches["g2"].id == "p1"

    # Weighted matching via make_embedding_matcher maximizes total similarity even when
    # greedy picks the first qualifying pair (g1->p1, g2->p2 = 1.80 < g1->p2, g2->p1 = 1.98).
    vectors = {
        "g1": [1.0, 0.0],
        "g2": [0.9, 0.43588989],
        "p1": [0.9, 0.43588989],
        "p2": [1.0, 0.0],
    }
    emb_matcher = make_embedding_matcher(lambda text: vectors[text], min_similarity=0.8)
    weighted_matches = match_predictions_to_gold(golds, preds, matcher=emb_matcher)
    assert weighted_matches["g1"] is not None and weighted_matches["g1"].id == "p2"
    assert weighted_matches["g2"] is not None and weighted_matches["g2"].id == "p1"


def test_conflict_scoring_requires_shared_non_null_group_id() -> None:
    from eval.schemas import ThreadPrediction

    answer_key = AnswerKey(
        slug="acme__api__issue-1",
        url="https://github.com/acme/api/issues/1",
        review_status="verified",
        facts=[
            GoldFact(id="g1", source_message_id="m1", claim="Deploy on Friday", lane="deploy", status="conflict", conflict_group_id="c1"),
            GoldFact(id="g2", source_message_id="m2", claim="Freeze deploys until Monday", lane="deploy", status="conflict", conflict_group_id="c1"),
        ],
    )
    mismatched_pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="recall",
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Deploy on Friday", lane="deploy", author="@a", date="2026-01-01", status="conflict", conflict_group_id="cg-1", evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m2", claim="Freeze deploys until Monday", lane="deploy", author="@b", date="2026-01-02", status="conflict", conflict_group_id="cg-2", evidence_verified=True),
        ],
    )
    score_mismatched = score_setup("recall", [answer_key], [mismatched_pred])
    assert score_mismatched.gold_conflict_groups == 1
    assert score_mismatched.conflicts_caught == 0
    assert any(f.kind == "missed_conflict" for f in score_mismatched.failures)

    null_group_pred = ThreadPrediction(
        slug="acme__api__issue-1",
        setup="recall",
        facts=[
            PredictedFact(id="p1", source_message_id="m1", claim="Deploy on Friday", lane="deploy", author="@a", date="2026-01-01", status="conflict", conflict_group_id=None, evidence_verified=True),
            PredictedFact(id="p2", source_message_id="m2", claim="Freeze deploys until Monday", lane="deploy", author="@b", date="2026-01-02", status="conflict", conflict_group_id=None, evidence_verified=True),
        ],
    )
    score_null = score_setup("recall", [answer_key], [null_group_pred])
    assert score_null.conflicts_caught == 0
    assert any(f.kind == "missed_conflict" for f in score_null.failures)


def test_replay_thread_recall_forwards_settings_and_uses_batch_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.ingest.workflow as workflow_mod
    import eval.runner as runner_mod
    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()

    from app.ingest.embedding_cache import embedding_cache

    embedding_cache.clear()
    fixture = _sample_fixture()
    captured: dict[str, object] = {}
    batch_sizes_seen: list[int] = []
    embed_texts_calls: list[list[str]] = []

    def fake_extract(messages, **kwargs):
        batch_sizes_seen.append(len(messages))
        return [
            CandidateFact(
                m.id,
                f"Claim {m.id}",
                "auth",
                m.author,
                "2026-01-01",
                m.body,
                0,
                len(m.body),
                True,
            )
            for m in messages
        ]

    def fake_embed_texts(texts, *, api_key, model, output_dimensionality, client=None):
        embed_texts_calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    real_build_proposals = workflow_mod.build_proposals

    def spy_build_proposals(*args, **kwargs):
        settings = kwargs["settings"]
        captured["gemini_chat_api_key"] = settings.gemini_chat_api_key
        captured["chat_api_key"] = settings.chat_api_key
        captured["chat_api_url"] = settings.chat_api_url
        captured["extract_batch_size"] = settings.extract_batch_size
        captured["embed_fn_is_default"] = kwargs["embed_fn"] is workflow_mod.embed_text
        return real_build_proposals(*args, **kwargs)

    monkeypatch.setattr(workflow_mod, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(runner_mod, "build_proposals", spy_build_proposals)

    pred = replay_thread_recall(
        fixture,
        groq_api_key="groq-unused",
        gemini_api_key="gem-embed-key",
        gemini_chat_api_key="gem-chat-key",
        chat_api_url="https://example.invalid/chat",
        extraction_model="fake-extract",
        extract_fn=fake_extract,
        judge_fn=lambda **_: JudgmentResult(
            judgment="unrelated", target_fact_id=None, reason="ok"
        ),
    )

    assert pred.error is None
    assert captured == {
        "gemini_chat_api_key": "gem-chat-key",
        "chat_api_key": "gem-chat-key",
        "chat_api_url": "https://example.invalid/chat",
        "extract_batch_size": 2,
        "embed_fn_is_default": True,
    }
    assert batch_sizes_seen == [2, 1]
    assert embed_texts_calls == [["Claim issue:1", "Claim comment:2"], ["Claim comment:3"]]
    assert len(pred.facts) == 3


