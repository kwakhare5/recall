from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

_MONTHS = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)


def parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def format_date_label(value: date | datetime) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]}"
