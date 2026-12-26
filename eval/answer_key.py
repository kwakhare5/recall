from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from eval.schemas import (
    LABELS_DIR,
    THREADS_DIR,
    AnswerKey,
    GoldFact,
    ThreadFixture,
)

from app.extract.client import CandidateFact, extract_facts
from app.extract.verify import verify_evidence_span
from app.ingest.service import StoredMessage


def _parse_iso_datetime(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def validate_answer_key(answer_key: AnswerKey, fixture: ThreadFixture) -> list[str]:
    """Return a list of schema/integrity errors for an AnswerKey against its ThreadFixture."""
    errors: list[str] = []
    if answer_key.slug != fixture.slug:
        errors.append(f"Slug mismatch: answer key '{answer_key.slug}' != fixture '{fixture.slug}'.")

    message_ids = {msg.external_message_id for msg in fixture.messages}
    fact_ids = [fact.id for fact in answer_key.facts]
    if len(fact_ids) != len(set(fact_ids)):
        errors.append("Duplicate gold fact ids found.")
    fact_id_set = set(fact_ids)

    for fact in answer_key.facts:
        if fact.source_message_id not in message_ids:
            errors.append(
                f"Fact '{fact.id}' references unknown source_message_id '{fact.source_message_id}'."
            )
        if fact.status == "dead":
            if not fact.killed_by_id:
                errors.append(f"Dead fact '{fact.id}' is missing killed_by_id.")
            elif fact.killed_by_id not in fact_id_set:
                errors.append(
                    f"Dead fact '{fact.id}' references unknown killed_by_id '{fact.killed_by_id}'."
                )
            elif fact.killed_by_id == fact.id:
                errors.append(f"Dead fact '{fact.id}' cannot kill itself.")
        if fact.status == "conflict" and not fact.conflict_group_id:
            errors.append(f"Conflict fact '{fact.id}' is missing conflict_group_id.")

    return errors


def load_verified_dataset(
    *,
    threads_dir: Path = THREADS_DIR,
    labels_dir: Path = LABELS_DIR,
    include_drafts: bool = False,
) -> tuple[list[tuple[ThreadFixture, AnswerKey]], dict[str, int]]:
    """Load validated fixture + answer-key pairs, gating out drafts unless explicitly allowed."""
    pairs: list[tuple[ThreadFixture, AnswerKey]] = []
    counts = {"verified": 0, "draft": 0, "invalid": 0}

    for label_path in sorted(labels_dir.glob("*.json")):
        answer_key = AnswerKey.model_validate_json(label_path.read_text(encoding="utf-8"))
        fixture_path = threads_dir / f"{answer_key.slug}.json"
        if not fixture_path.exists():
            raise FileNotFoundError(
                f"Missing frozen thread fixture for answer key '{answer_key.slug}': {fixture_path}"
            )
        fixture = ThreadFixture.model_validate_json(fixture_path.read_text(encoding="utf-8"))
        errors = validate_answer_key(answer_key, fixture)
        if errors:
            counts["invalid"] += 1
            raise ValueError(f"Invalid answer key '{label_path.name}': " + "; ".join(errors))

        if answer_key.review_status == "verified":
            counts["verified"] += 1
            pairs.append((fixture, answer_key))
        else:
            counts["draft"] += 1
            if include_drafts:
                pairs.append((fixture, answer_key))

    return pairs, counts


def draft_answer_key(
    fixture: ThreadFixture,
    *,
    api_key: str,
    model: str | None,
    extractor: Callable[..., list[CandidateFact]] = extract_facts,
) -> AnswerKey:
    """Create a review_status='draft' AnswerKey using Recall's extractor and verbatim verifier."""
    messages = [
        StoredMessage(
            id=msg.external_message_id,
            source_id=fixture.slug,
            external_message_id=msg.external_message_id,
            author=msg.author,
            posted_at=_parse_iso_datetime(msg.posted_at),
            body=msg.body,
        )
        for msg in fixture.messages
    ]
    bodies_by_id = {msg.external_message_id: msg.body for msg in fixture.messages}
    candidates = extractor(messages, api_key=api_key, model=model)

    gold_facts: list[GoldFact] = []
    for idx, candidate in enumerate(candidates, start=1):
        body = bodies_by_id.get(candidate.source_message_id, "")
        _, _, verified = verify_evidence_span(body, candidate.evidence_quote)
        gold_facts.append(
            GoldFact(
                id=f"gold-{idx}",
                source_message_id=candidate.source_message_id,
                claim=candidate.claim,
                lane=candidate.lane,
                status="live",
                evidence_quote=candidate.evidence_quote,
                evidence_verified=verified,
            )
        )

    return AnswerKey(
        slug=fixture.slug,
        url=fixture.url,
        review_status="draft",
        notes="Draft generated automatically. Human must verify live/dead/conflict labels before official scoring.",
        facts=gold_facts,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or draft Recall eval answer keys.")
    sub = parser.add_subparsers(dest="command", required=True)

    validate_cmd = sub.add_parser("validate", help="Validate answer keys against frozen thread fixtures.")
    validate_cmd.add_argument("--threads-dir", type=Path, default=THREADS_DIR)
    validate_cmd.add_argument("--labels-dir", type=Path, default=LABELS_DIR)
    validate_cmd.add_argument("--include-drafts", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "validate":
        pairs, counts = load_verified_dataset(
            threads_dir=args.threads_dir,
            labels_dir=args.labels_dir,
            include_drafts=args.include_drafts,
        )
        print(
            f"Validated: {counts['verified']} verified, {counts['draft']} draft, "
            f"{counts['invalid']} invalid ({len(pairs)} loaded)."
        )
        if counts["draft"] > 0 and not args.include_drafts:
            print("Note: draft files excluded from official scoring. Review and set review_status='verified'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
