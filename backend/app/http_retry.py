from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
from typing import TypeVar

import httpx

RETRYABLE_STATUS_CODES = frozenset({429, 503})
_T = TypeVar("_T")


def retry_delay_seconds(
    response: httpx.Response | None,
    attempt: int,
    *,
    base_seconds: float = 0.5,
    max_seconds: float = 30.0,
) -> float:
    """Compute bounded retry delay from Retry-After (seconds or HTTP-date) or backoff."""
    if response is not None:
        header = response.headers.get("Retry-After")
        if header is not None:
            raw = header.strip()
            if raw:
                try:
                    seconds = float(raw)
                except ValueError:
                    try:
                        target = parsedate_to_datetime(raw)
                        if target.tzinfo is None:
                            target = target.replace(tzinfo=timezone.utc)
                        delta = (target - datetime.now(timezone.utc)).total_seconds()
                        return min(max(delta, 0.0), max_seconds)
                    except (TypeError, ValueError, OverflowError):
                        pass
                else:
                    if not math.isnan(seconds):
                        return min(max(seconds, 0.0), max_seconds)
    return min(max(base_seconds * (2**attempt), 0.0), max_seconds)


def parse_with_single_retry(
    call: Callable[[], str],
    parse: Callable[[str], _T],
    error_message: str,
) -> _T:
    """Run call() and parse() with one retry when parsing raises ValueError or TypeError."""
    for attempt in range(2):
        content = call()
        try:
            return parse(content)
        except (ValueError, TypeError) as exc:
            if attempt == 1:
                raise ValueError(error_message) from exc
    raise RuntimeError("Unreachable retry loop exit")  # pragma: no cover
