from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from dotenv import load_dotenv

from app.db import connect, run_migrations
from app.ingest.github import fetch_github_thread, parse_github_url
from app.ingest.service import ingest_github_url, ingest_raw_text

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _get_database_url() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def test_parse_github_url_accepts_issues_and_prs() -> None:
    issue = parse_github_url("https://github.com/acme/recall/issues/42?tab=comments#top")
    assert issue.owner == "acme"
    assert issue.repo == "recall"
    assert issue.number == 42
    assert issue.kind == "github_issue"
    assert issue.canonical_url == "https://github.com/acme/recall/issues/42"

    pr = parse_github_url("https://github.com/acme/recall/pull/99/")
    assert pr.kind == "github_pr"
    assert pr.canonical_url == "https://github.com/acme/recall/pull/99"


def test_parse_github_url_rejects_invalid_urls() -> None:
    with pytest.raises(ValueError):
        parse_github_url("https://example.com/acme/recall/issues/1")
    with pytest.raises(ValueError):
        parse_github_url("https://github.com/acme/recall/discussions/1")


def test_fetch_pr_reads_all_four_endpoints_paginates_and_skips_empty_reviews() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        path = request.url.path
        page = request.url.params.get("page")

        if path == "/repos/acme/recall/issues/10":
            return httpx.Response(
                200,
                json={
                    "id": 100,
                    "title": "Switch auth to cookies",
                    "body": "Proposal: use session cookies.",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                },
            )
        if path == "/repos/acme/recall/issues/10/comments" and page is None:
            return httpx.Response(
                200,
                headers={
                    "Link": '<https://api.github.com/repos/acme/recall/issues/10/comments?per_page=100&page=2>; rel="next"'
                },
                json=[
                    {
                        "id": 101,
                        "body": "First page comment.",
                        "user": {"login": "dev"},
                        "created_at": "2026-01-11T10:00:00Z",
                    }
                ],
            )
        if path == "/repos/acme/recall/issues/10/comments" and page == "2":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 105,
                        "body": "Second page comment.",
                        "user": {"login": "sam"},
                        "created_at": "2026-01-12T10:00:00Z",
                    }
                ],
            )
        if path == "/repos/acme/recall/pulls/10/reviews":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 101,
                        "body": "   ",  # empty review summary should be skipped
                        "user": {"login": "bot"},
                        "submitted_at": "2026-01-12T12:00:00Z",
                    },
                    {
                        "id": 102,
                        "body": "Approved: cookies are safer.",
                        "user": {"login": "lead"},
                        "submitted_at": "2026-01-13T10:00:00Z",
                    },
                ],
            )
        if path == "/repos/acme/recall/pulls/10/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 101,
                        "body": "Set HttpOnly on the cookie.",
                        "user": {"login": "sec"},
                        "created_at": "2026-01-14T10:00:00Z",
                    }
                ],
            )
        return httpx.Response(404, json={"message": f"unexpected {path}"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        thread = fetch_github_thread("https://github.com/acme/recall/pull/10", client=client)

    assert thread.kind == "github_pr"
    assert thread.title == "Switch auth to cookies"
    assert [m.external_message_id for m in thread.messages] == [
        "issue:100",
        "comment:101",
        "comment:105",
        "review:102",
        "review_comment:101",
    ]
    assert any("/pulls/10/reviews" in u for u in seen_urls)
    assert any("/pulls/10/comments" in u for u in seen_urls)


def test_fetch_issue_only_hits_two_endpoints() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/repos/acme/recall/issues/7":
            return httpx.Response(
                200,
                json={
                    "id": 70,
                    "title": "Rate limit",
                    "body": "Limit is 60 req/min.",
                    "user": {"login": "dev"},
                    "created_at": "2026-01-05T08:00:00Z",
                },
            )
        if request.url.path == "/repos/acme/recall/issues/7/comments":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        thread = fetch_github_thread("https://github.com/acme/recall/issues/7", client=client)

    assert thread.kind == "github_issue"
    assert seen_paths == [
        "/repos/acme/recall/issues/7",
        "/repos/acme/recall/issues/7/comments",
    ]
    assert [m.external_message_id for m in thread.messages] == ["issue:70"]


def test_fetch_pr_subfetches_run_concurrently_sort_deterministically_and_skip_empty_bodies() -> None:
    barrier = threading.Barrier(3, timeout=2.0)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/recall/issues/11":
            return httpx.Response(
                200,
                json={
                    "id": 110,
                    "title": "Parallel fetch",
                    "body": "Root PR body.",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                },
            )
        if path == "/repos/acme/recall/issues/11/comments":
            barrier.wait()
            return httpx.Response(
                200,
                json=[
                    {"id": 112, "body": "   ", "user": {"login": "bot"}, "created_at": "2026-01-11T10:00:00Z"},
                    {"id": 111, "body": "Late comment.", "user": {"login": "dev"}, "created_at": "2026-01-12T10:00:00Z"},
                ],
            )
        if path == "/repos/acme/recall/pulls/11/reviews":
            barrier.wait()
            return httpx.Response(
                200,
                json=[
                    {"id": 212, "body": "", "user": {"login": "bot"}, "submitted_at": "2026-01-11T09:00:00Z"},
                    {"id": 211, "body": "Same timestamp review.", "user": {"login": "lead"}, "submitted_at": "2026-01-12T10:00:00Z"},
                ],
            )
        if path == "/repos/acme/recall/pulls/11/comments":
            barrier.wait()
            return httpx.Response(
                200,
                json=[
                    {"id": 312, "body": "\n\t", "user": {"login": "bot"}, "created_at": "2026-01-11T08:00:00Z"},
                    {"id": 311, "body": "Earliest review comment.", "user": {"login": "sec"}, "created_at": "2026-01-11T10:00:00Z"},
                ],
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        thread = fetch_github_thread("https://github.com/acme/recall/pull/11", client=client)

    assert [m.external_message_id for m in thread.messages] == [
        "issue:110",
        "review_comment:311",
        "comment:111",
        "review:211",
    ]


def test_fetch_pr_propagates_subfetch_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/recall/issues/12":
            return httpx.Response(
                200,
                json={
                    "id": 120,
                    "title": "Error case",
                    "body": "Root body.",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                },
            )
        if path == "/repos/acme/recall/pulls/12/reviews":
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            fetch_github_thread("https://github.com/acme/recall/pull/12", client=client)


def test_ingest_raw_and_github_reimport_dedup_per_card() -> None:
    url = _get_database_url()
    run_migrations(url)

    call_round = {"n": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/recall/issues/88":
            return httpx.Response(
                200,
                json={
                    "id": 880,
                    "title": "API limits",
                    "body": "Keep rate limit at 60 req/min.",
                    "user": {"login": "dev"},
                    "created_at": "2026-01-12T09:00:00Z",
                },
            )
        if request.url.path == "/repos/acme/recall/issues/88/comments":
            comments = [
                {
                    "id": 881,
                    "body": "Confirmed for v1.",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-12T10:00:00Z",
                }
            ]
            if call_round["n"] >= 2:
                comments.append(
                    {
                        "id": 882,
                        "body": "Raise limit to 120 req/min.",
                        "user": {"login": "sam"},
                        "created_at": "2026-01-13T10:00:00Z",
                    }
                )
            return httpx.Response(200, json=comments)
        return httpx.Response(404)

    with connect(url) as conn:
        with conn.cursor() as cur:
            tag = uuid4().hex
            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                (f"card-a-{tag}",),
            )
            card_a = str(cur.fetchone()[0])
            cur.execute(
                "INSERT INTO cards (name, subtitle) VALUES (%s, '') RETURNING id",
                (f"card-b-{tag}",),
            )
            card_b = str(cur.fetchone()[0])

        raw_res = ingest_raw_text(
            conn,
            card_id=card_a,
            kind="call_note",
            title="Kickoff notes",
            author="@maya",
            posted_at=datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc),
            body="Use Postgres for v1.",
        )
        assert raw_res.reused_source is False
        assert len(raw_res.new_messages) == 1
        assert raw_res.new_messages[0].external_message_id == "raw"

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            first = ingest_github_url(
                conn,
                card_id=card_a,
                url="https://github.com/acme/recall/issues/88",
                client=client,
            )
            assert first.reused_source is False
            assert len(first.new_messages) == 2
            assert first.skipped_count == 0

            # Re-import into same Card with one new comment: skips 2, returns 1 new.
            call_round["n"] = 2
            second = ingest_github_url(
                conn,
                card_id=card_a,
                url="https://github.com/acme/recall/issues/88",
                client=client,
            )
            assert second.reused_source is True
            assert second.source_id == first.source_id
            assert second.skipped_count == 2
            assert [m.external_message_id for m in second.new_messages] == ["comment:882"]

            # Import same URL into a different Card: independent Source with all 3 messages.
            other_card = ingest_github_url(
                conn,
                card_id=card_b,
                url="https://github.com/acme/recall/issues/88",
                client=client,
            )
            assert other_card.reused_source is False
            assert other_card.source_id != first.source_id
            assert len(other_card.new_messages) == 3

        conn.rollback()
