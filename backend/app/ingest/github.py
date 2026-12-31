from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import urlparse

import httpx

from app.http_retry import request_with_retry

SourceKind = Literal["github_issue", "github_pr"]

_GITHUB_PATH_RE = re.compile(r"^/([^/]+)/([^/]+)/(issues|pull)/(\d+)/?$")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


@dataclass(frozen=True)
class GitHubRef:
    owner: str
    repo: str
    number: int
    kind: SourceKind

    @property
    def canonical_url(self) -> str:
        segment = "pull" if self.kind == "github_pr" else "issues"
        return f"https://github.com/{self.owner}/{self.repo}/{segment}/{self.number}"


def compute_content_hash(body: str) -> str:
    """Return a stable SHA-256 hex digest of a message body for edit detection."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IngestedMessage:
    external_message_id: str
    author: str
    posted_at: datetime
    body: str
    path: str | None = None
    diff_hunk: str | None = None
    html_url: str | None = None
    author_association: str | None = None
    review_state: str | None = None
    content_hash: str | None = None


@dataclass(frozen=True)
class GitHubThread:
    kind: SourceKind
    url: str
    title: str
    author: str
    date: date
    body: str
    messages: list[IngestedMessage]
    etag: str | None = None
    not_modified: bool = False
    pr_merged: bool | None = None
    pr_draft: bool | None = None
    merged_by: str | None = None
    closed_at: datetime | None = None


def parse_github_url(url: str) -> GitHubRef:
    """Parse a GitHub issue or pull request URL into a structured reference."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != "github.com":
        raise ValueError(f"Expected a github.com issue or PR URL: {url}")

    match = _GITHUB_PATH_RE.match(parsed.path)
    if not match:
        raise ValueError(f"Expected github.com/<owner>/<repo>/issues|pull/<number>: {url}")

    owner, repo, segment, number_str = match.groups()
    kind: SourceKind = "github_pr" if segment == "pull" else "github_issue"
    return GitHubRef(owner=owner, repo=repo, number=int(number_str), kind=kind)


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    match = _NEXT_LINK_RE.search(link_header)
    return match.group(1) if match else None


def parse_iso_datetime(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _parse_datetime(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    return parse_iso_datetime(raw)


def _format_author(user: dict | None) -> str:
    login = (user or {}).get("login")
    if login:
        return f"@{login}"
    return "@unknown"


def _fetch_paginated(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    since: str | None = None,
) -> list[dict]:
    items: list[dict] = []
    next_url: str | None = url
    while next_url is not None:
        current_url = next_url
        params: dict[str, object] | None = None
        if current_url == url:
            params = {"per_page": 100}
            if since:
                params["since"] = since
        response = request_with_retry(
            lambda u=current_url, p=params: client.get(u, headers=headers, params=p)
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError(f"Expected list response from GitHub endpoint: {current_url}")
        items.extend(payload)
        next_url = _next_link(response.headers.get("Link"))
    return items


def _build_headers(github_token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "recall-backend",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    return headers


def fetch_github_thread(
    url: str,
    *,
    github_token: str | None = None,
    client: httpx.Client | None = None,
    if_none_match: str | None = None,
    since: str | None = None,
) -> GitHubThread:
    """Fetch a GitHub issue (2 endpoints) or PR (all 4+1 endpoints) with Link pagination."""
    ref = parse_github_url(url)
    base = f"https://api.github.com/repos/{ref.owner}/{ref.repo}"
    headers = _build_headers(github_token)

    def _run(http_client: httpx.Client) -> GitHubThread:
        issue_headers = {**headers}
        if if_none_match:
            issue_headers["If-None-Match"] = if_none_match
        issue_resp = request_with_retry(
            lambda: http_client.get(f"{base}/issues/{ref.number}", headers=issue_headers)
        )
        if issue_resp.status_code == 304:
            return GitHubThread(
                kind=ref.kind,
                url=ref.canonical_url,
                title=f"{ref.owner}/{ref.repo}#{ref.number}",
                author="@unknown",
                date=datetime.now(timezone.utc).date(),
                body="",
                messages=[],
                etag=issue_resp.headers.get("ETag") or if_none_match,
                not_modified=True,
            )
        issue_resp.raise_for_status()
        issue_data = issue_resp.json()
        response_etag = issue_resp.headers.get("ETag")

        main_author = _format_author(issue_data.get("user"))
        main_posted_at = _parse_datetime(issue_data.get("created_at"))
        main_body = issue_data.get("body") or ""
        title = issue_data.get("title") or f"{ref.owner}/{ref.repo}#{ref.number}"
        closed_at = _parse_datetime(issue_data["closed_at"]) if issue_data.get("closed_at") else None

        messages: list[IngestedMessage] = []
        if main_body.strip():
            messages.append(
                IngestedMessage(
                    external_message_id=f"issue:{issue_data['id']}",
                    author=main_author,
                    posted_at=main_posted_at,
                    body=main_body,
                    html_url=issue_data.get("html_url") or ref.canonical_url,
                    author_association=issue_data.get("author_association") or None,
                    content_hash=compute_content_hash(main_body),
                )
            )

        pr_merged: bool | None = None
        pr_draft: bool | None = None
        merged_by: str | None = None

        if ref.kind == "github_pr":
            with ThreadPoolExecutor(max_workers=4) as executor:
                comments_future = executor.submit(
                    _fetch_paginated,
                    http_client,
                    f"{base}/issues/{ref.number}/comments",
                    headers=headers,
                    since=since,
                )
                reviews_future = executor.submit(
                    _fetch_paginated,
                    http_client,
                    f"{base}/pulls/{ref.number}/reviews",
                    headers=headers,
                )
                review_comments_future = executor.submit(
                    _fetch_paginated,
                    http_client,
                    f"{base}/pulls/{ref.number}/comments",
                    headers=headers,
                    since=since,
                )
                pr_meta_future = executor.submit(
                    lambda: request_with_retry(
                        lambda: http_client.get(f"{base}/pulls/{ref.number}", headers=headers)
                    )
                )
                comments = comments_future.result()
                reviews = reviews_future.result()
                review_comments = review_comments_future.result()
                pr_resp = pr_meta_future.result()
                if pr_resp.status_code == 200:
                    pr_data = pr_resp.json()
                    if isinstance(pr_data, dict):
                        if "merged" in pr_data:
                            pr_merged = bool(pr_data["merged"])
                        if "draft" in pr_data:
                            pr_draft = bool(pr_data["draft"])
                        if isinstance(pr_data.get("merged_by"), dict):
                            merged_by = _format_author(pr_data["merged_by"])
                        if pr_data.get("closed_at"):
                            closed_at = _parse_datetime(pr_data["closed_at"])
                elif pr_resp.status_code != 404:
                    pr_resp.raise_for_status()
        else:
            comments = _fetch_paginated(
                http_client,
                f"{base}/issues/{ref.number}/comments",
                headers=headers,
                since=since,
            )
            reviews = []
            review_comments = []

        for comment in comments:
            body = comment.get("body") or ""
            if not body.strip():
                continue
            messages.append(
                IngestedMessage(
                    external_message_id=f"comment:{comment['id']}",
                    author=_format_author(comment.get("user")),
                    posted_at=_parse_datetime(comment.get("created_at")),
                    body=body,
                    html_url=comment.get("html_url") or None,
                    author_association=comment.get("author_association") or None,
                    content_hash=compute_content_hash(body),
                )
            )

        # Skip empty bodies such as bare approvals
        for review in reviews:
            body = review.get("body") or ""
            if not body.strip():
                continue
            messages.append(
                IngestedMessage(
                    external_message_id=f"review:{review['id']}",
                    author=_format_author(review.get("user")),
                    posted_at=_parse_datetime(review.get("submitted_at") or review.get("created_at")),
                    body=body,
                    html_url=review.get("html_url") or None,
                    author_association=review.get("author_association") or None,
                    review_state=review.get("state") or None,
                    content_hash=compute_content_hash(body),
                )
            )

        for review_comment in review_comments:
            body = review_comment.get("body") or ""
            if not body.strip():
                continue
            messages.append(
                IngestedMessage(
                    external_message_id=f"review_comment:{review_comment['id']}",
                    author=_format_author(review_comment.get("user")),
                    posted_at=_parse_datetime(review_comment.get("created_at")),
                    body=body,
                    path=review_comment.get("path") or None,
                    diff_hunk=review_comment.get("diff_hunk") or None,
                    html_url=review_comment.get("html_url") or None,
                    author_association=review_comment.get("author_association") or None,
                    content_hash=compute_content_hash(body),
                )
            )

        messages.sort(key=lambda msg: (msg.posted_at, msg.external_message_id))
        return GitHubThread(
            kind=ref.kind,
            url=ref.canonical_url,
            title=title,
            author=main_author,
            date=main_posted_at.date(),
            body=main_body,
            messages=messages,
            etag=response_etag,
            not_modified=False,
            pr_merged=pr_merged,
            pr_draft=pr_draft,
            merged_by=merged_by,
            closed_at=closed_at,
        )

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as managed_client:
        return _run(managed_client)
