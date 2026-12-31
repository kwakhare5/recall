from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

EVAL_DIR = Path(__file__).resolve().parent
DATA_DIR = EVAL_DIR / "data"
THREADS_DIR = DATA_DIR / "threads"
LABELS_DIR = DATA_DIR / "labels"
RESULTS_DIR = EVAL_DIR / "results"

ReviewStatus = Literal["draft", "verified"]
FactStatus = Literal["live", "dead", "conflict"]
SourceKind = Literal["github_issue", "github_pr"]

_GITHUB_URL_RE = re.compile(
    r"^https?://github\.com/([^/]+)/([^/]+)/(issues|pull)/(\d+)/?$",
    re.IGNORECASE,
)


def thread_slug_from_url(url: str) -> str:
    """Build a stable filename-safe slug from a GitHub issue or PR URL."""
    match = _GITHUB_URL_RE.match(url.strip())
    if not match:
        raise ValueError(f"Expected github.com/<owner>/<repo>/issues|pull/<number>: {url}")
    owner, repo, segment, number = match.groups()
    kind_tag = "pr" if segment.lower() == "pull" else "issue"
    raw = f"{owner}__{repo}__{kind_tag}-{number}".lower()
    return re.sub(r"[^a-z0-9._-]+", "-", raw)


class FixtureMessage(BaseModel):
    external_message_id: str = Field(min_length=1)
    author: str = Field(min_length=1)
    posted_at: str = Field(min_length=1)
    body: str
    path: str | None = None
    diff_hunk: str | None = None
    html_url: str | None = None
    author_association: str | None = None
    review_state: str | None = None
    content_hash: str | None = None


class ThreadFixture(BaseModel):
    slug: str = Field(min_length=1)
    url: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    kind: SourceKind
    title: str = Field(min_length=1)
    author: str = Field(min_length=1)
    date: str = Field(min_length=1)
    pr_merged: bool | None = None
    pr_draft: bool | None = None
    merged_by: str | None = None
    closed_at: str | None = None
    messages: list[FixtureMessage] = Field(default_factory=list)


class GoldFact(BaseModel):
    id: str = Field(min_length=1)
    source_message_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    status: FactStatus
    evidence_quote: str = ""
    evidence_verified: bool = False
    killed_by_id: str | None = None
    conflict_group_id: str | None = None


class AnswerKey(BaseModel):
    slug: str = Field(min_length=1)
    url: str = Field(min_length=1)
    review_status: ReviewStatus = "draft"
    notes: str = ""
    facts: list[GoldFact] = Field(default_factory=list)


class PredictedFact(BaseModel):
    id: str = Field(min_length=1)
    source_message_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    author: str = Field(min_length=1)
    date: str = Field(min_length=1)
    status: FactStatus
    evidence_quote: str = ""
    evidence_verified: bool = False
    replaces_fact_id: str | None = None
    killed_by_fact_id: str | None = None
    conflict_group_id: str | None = None
    judgment_reason: str = ""


class ThreadPrediction(BaseModel):
    slug: str = Field(min_length=1)
    setup: str = Field(min_length=1)
    model: str = ""
    latency_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    facts: list[PredictedFact] = Field(default_factory=list)
    error: str | None = None
