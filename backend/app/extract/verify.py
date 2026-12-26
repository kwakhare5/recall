from __future__ import annotations


def verify_evidence_span(message_body: str, quote: str) -> tuple[int | None, int | None, bool]:
    """Check whether quote appears verbatim in message_body.

    Returns (start, end, True) on exact substring match, or (None, None, False) on miss.
    """
    if not message_body or not quote:
        return (None, None, False)

    start = message_body.find(quote)
    if start == -1:
        return (None, None, False)

    return (start, start + len(quote), True)
