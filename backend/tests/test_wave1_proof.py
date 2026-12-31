from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import uuid4

from app.api.serializers import _derive_github_message_url, fetch_card_detail


def test_derive_github_message_url_maps_all_kinds() -> None:
    base = "https://github.com/acme/repo/pull/42"
    assert _derive_github_message_url(base, "comment:123") == f"{base}#issuecomment-123"
    assert _derive_github_message_url(base, "review:456") == f"{base}#pullrequestreview-456"
    assert _derive_github_message_url(base, "review_comment:789") == f"{base}#discussion_r789"
    assert _derive_github_message_url(base, "issue:99") == base
    assert _derive_github_message_url(base, "raw") is None
    assert _derive_github_message_url(None, "comment:123") is None


def test_fetch_card_detail_includes_inline_message_proof_fields() -> None:
    card_id = uuid4()
    src_id = uuid4()
    fact_id = uuid4()
    posted_at = datetime(2026, 1, 14, 12, 0, tzinfo=timezone.utc)

    class _Cur:
        def __init__(self) -> None:
            self._idx = 0

        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, _sql: str, _params: object = None) -> None:
            self._idx += 1

        def fetchall(self) -> list[tuple[object, ...]]:
            if self._idx == 1:
                return [
                    (
                        card_id,
                        "card",
                        "sub",
                        posted_at,
                        src_id,
                        card_id,
                        "github_pr",
                        "PR #42",
                        "@maya",
                        date(2026, 1, 14),
                        "https://github.com/acme/repo/pull/42",
                        "Opening body",
                    )
                ]
            return [
                (
                    fact_id,
                    card_id,
                    src_id,
                    "Use cookies",
                    "auth",
                    "@maya",
                    date(2026, 1, 14),
                    "live",
                    "Use  cookies",
                    True,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    0,
                    12,
                    "Use  cookies everywhere.",
                    "@maya",
                    posted_at,
                    "comment:777",
                )
            ]

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

    detail = fetch_card_detail(_Conn(), card_id)  # type: ignore[arg-type]
    assert detail is not None
    fact = detail["facts"][0]
    assert fact["evidenceStart"] == 0
    assert fact["evidenceEnd"] == 12
    assert fact["messageBody"] == "Use  cookies everywhere."
    assert fact["messageAuthor"] == "@maya"
    assert fact["messageDate"] == "2026-01-14"
    assert fact["messageUrl"] == "https://github.com/acme/repo/pull/42#issuecomment-777"
