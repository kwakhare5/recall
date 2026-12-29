from __future__ import annotations


def _collapse_whitespace_with_map(text: str) -> tuple[str, list[int]]:
    """Collapse runs of whitespace to single spaces and record each char's original index."""
    norm_chars: list[str] = []
    orig_indices: list[int] = []
    for idx, ch in enumerate(text):
        if ch.isspace():
            if norm_chars and norm_chars[-1] != " ":
                norm_chars.append(" ")
                orig_indices.append(idx)
        else:
            norm_chars.append(ch)
            orig_indices.append(idx)
    return "".join(norm_chars), orig_indices


def verify_evidence_span(message_body: str, quote: str) -> tuple[int | None, int | None, bool]:
    """Check whether quote appears verbatim in message_body.

    Returns (start, end, True) on exact substring match (fast path) or when
    only whitespace runs differ, mapping back to exact original offsets in
    message_body. Word, punctuation, or case mismatches return (None, None, False).
    """
    if not message_body or not quote:
        return (None, None, False)

    start = message_body.find(quote)
    if start != -1:
        return (start, start + len(quote), True)

    norm_quote = " ".join(quote.split())
    if not norm_quote:
        return (None, None, False)

    norm_body, orig_indices = _collapse_whitespace_with_map(message_body)
    match_idx = norm_body.find(norm_quote)
    if match_idx == -1:
        return (None, None, False)

    orig_start = orig_indices[match_idx]
    orig_end = orig_indices[match_idx + len(norm_quote) - 1] + 1
    return (orig_start, orig_end, True)
