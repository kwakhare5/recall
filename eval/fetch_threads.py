from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Callable

import httpx

from dotenv import load_dotenv

from eval.schemas import (
    BACKEND_DIR,
    THREADS_DIR,
    FixtureMessage,
    ThreadFixture,
    thread_slug_from_url,
)

from app.ingest.github import GitHubThread, fetch_github_thread, parse_github_url


def thread_to_fixture(thread: GitHubThread) -> ThreadFixture:
    """Convert a fetched GitHubThread into a chronologically ordered ThreadFixture."""
    ref = parse_github_url(thread.url)
    ordered = sorted(
        thread.messages,
        key=lambda msg: (msg.posted_at, msg.external_message_id),
    )
    return ThreadFixture(
        slug=thread_slug_from_url(ref.canonical_url),
        url=ref.canonical_url,
        repo=f"{ref.owner}/{ref.repo}",
        kind=ref.kind,
        title=thread.title,
        author=thread.author,
        date=thread.date.isoformat(),
        pr_merged=thread.pr_merged,
        pr_draft=thread.pr_draft,
        merged_by=thread.merged_by,
        closed_at=thread.closed_at.isoformat() if thread.closed_at is not None else None,
        messages=[
            FixtureMessage(
                external_message_id=msg.external_message_id,
                author=msg.author,
                posted_at=msg.posted_at.isoformat(),
                body=msg.body,
                path=msg.path,
                diff_hunk=msg.diff_hunk,
                html_url=msg.html_url,
                author_association=msg.author_association,
                review_state=msg.review_state,
                content_hash=msg.content_hash,
            )
            for msg in ordered
        ],
    )


def load_url_list(path: Path) -> list[str]:
    """Read non-empty, non-comment GitHub URLs from a text file."""
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        urls.append(cleaned)
    return urls


def freeze_threads(
    urls: list[str],
    *,
    output_dir: Path = THREADS_DIR,
    github_token: str | None = None,
    force: bool = False,
    fetcher: Callable[..., GitHubThread] = fetch_github_thread,
    client: httpx.Client | None = None,
) -> dict[str, list[str]]:
    """Fetch and freeze public GitHub threads into local JSON files."""
    output_dir.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    skipped: list[str] = []

    for url in urls:
        slug = thread_slug_from_url(url)
        target = output_dir / f"{slug}.json"
        if target.exists() and not force:
            skipped.append(slug)
            continue

        thread = fetcher(url, github_token=github_token, client=client)
        fixture = thread_to_fixture(thread)
        target.write_text(fixture.model_dump_json(indent=2), encoding="utf-8")
        saved.append(slug)

    return {"saved": saved, "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and freeze public GitHub threads for Recall eval.")
    parser.add_argument("--urls-file", type=Path, required=True, help="Text file with one GitHub issue/PR URL per line.")
    parser.add_argument("--output-dir", type=Path, default=THREADS_DIR, help="Directory to write frozen JSON fixtures.")
    parser.add_argument("--force", action="store_true", help="Re-fetch and overwrite existing fixtures.")
    args = parser.parse_args(argv)

    load_dotenv(BACKEND_DIR / ".env", override=False)
    urls = load_url_list(args.urls_file)
    token = os.getenv("GITHUB_TOKEN", "").strip() or None
    result = freeze_threads(urls, output_dir=args.output_dir, github_token=token, force=args.force)
    print(f"Saved {len(result['saved'])} thread(s), skipped {len(result['skipped'])} existing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
