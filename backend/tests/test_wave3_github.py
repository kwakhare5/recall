from __future__ import annotations

from datetime import datetime, timezone

import httpx

from app.ingest.github import IngestedMessage, compute_content_hash, fetch_github_thread
from app.ingest.service import detect_edited_messages


def test_fetch_github_pr_returns_authority_metadata_and_handles_304() -> None:
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.headers.get("If-None-Match")))
        path = request.url.path
        if path == "/repos/acme/repo/issues/42":
            if request.headers.get("If-None-Match") == '"etag-42"':
                return httpx.Response(304, headers={"ETag": '"etag-42"'})
            return httpx.Response(
                200,
                headers={"ETag": '"etag-42"'},
                json={
                    "id": 420,
                    "title": "Switch auth",
                    "body": "Move to cookies.",
                    "html_url": "https://github.com/acme/repo/pull/42",
                    "author_association": "MEMBER",
                    "user": {"login": "maya"},
                    "created_at": "2026-01-10T10:00:00Z",
                },
            )
        if path == "/repos/acme/repo/pulls/42":
            return httpx.Response(
                200,
                json={
                    "merged": True,
                    "draft": False,
                    "merged_by": {"login": "lead"},
                    "closed_at": "2026-01-12T10:00:00Z",
                },
            )
        if path == "/repos/acme/repo/pulls/42/reviews":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 7,
                        "body": "LGTM, cookies are safer.",
                        "state": "APPROVED",
                        "author_association": "OWNER",
                        "html_url": "https://github.com/acme/repo/pull/42#pullrequestreview-7",
                        "user": {"login": "lead"},
                        "submitted_at": "2026-01-11T10:00:00Z",
                    }
                ],
            )
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        thread = fetch_github_thread("https://github.com/acme/repo/pull/42", client=client)
        cached = fetch_github_thread(
            "https://github.com/acme/repo/pull/42",
            client=client,
            if_none_match=thread.etag,
        )

    assert thread.etag == '"etag-42"'
    assert thread.not_modified is False
    assert thread.pr_merged is True
    assert thread.pr_draft is False
    assert thread.merged_by == "@lead"
    assert thread.closed_at == datetime(2026, 1, 12, 10, 0, tzinfo=timezone.utc)
    review_msg = next(m for m in thread.messages if m.external_message_id == "review:7")
    assert review_msg.review_state == "APPROVED"
    assert review_msg.author_association == "OWNER"
    assert review_msg.html_url == "https://github.com/acme/repo/pull/42#pullrequestreview-7"
    assert review_msg.content_hash == compute_content_hash("LGTM, cookies are safer.")

    assert cached.not_modified is True
    assert cached.messages == []
    assert calls[-1] == ("/repos/acme/repo/issues/42", '"etag-42"')


def test_detect_edited_messages_splits_new_and_changed() -> None:
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    unchanged = IngestedMessage("comment:1", "@a", t, "same", content_hash=compute_content_hash("same"))
    edited = IngestedMessage("comment:2", "@a", t, "new body", content_hash=compute_content_hash("new body"))
    brand_new = IngestedMessage("comment:3", "@b", t, "added", content_hash=compute_content_hash("added"))

    unseen, changed = detect_edited_messages(
        [unchanged, edited, brand_new],
        {
            "comment:1": compute_content_hash("same"),
            "comment:2": compute_content_hash("old body"),
        },
    )
    assert [m.external_message_id for m in unseen] == ["comment:3"]
    assert [m.external_message_id for m in changed] == ["comment:2"]
