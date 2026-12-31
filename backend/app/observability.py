from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.db import has_v4_schema

REQUEST_LOGGER = logging.getLogger("recall.request")

# Intentionally empty by default so unknown models record NULL instead of fake $0.00.
# Override via MODEL_PRICING_JSON (per-1M-token rates), e.g.:
# '{"llama-3.3-70b-versatile":{"input":0.59,"output":0.79}}'
DEFAULT_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {}

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_SPAN_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")
_SIX_PLACES = Decimal("0.000001")
_ONE_MILLION = Decimal("1000000")

_request_spans: ContextVar[list[tuple[str, float]] | None] = ContextVar(
    "recall_request_spans",
    default=None,
)


def _resolve_request_id(header_value: str | None) -> str:
    if header_value and _SAFE_REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return uuid4().hex


def _sanitize_span_name(name: str) -> str:
    cleaned = _SAFE_SPAN_NAME_RE.sub("_", name.strip())
    return cleaned or "span"


def record_timing_span(name: str, duration_ms: float) -> None:
    """Append a timing span to the active request context, if one exists."""
    spans = _request_spans.get()
    if spans is None:
        return
    ms = float(duration_ms)
    if not math.isfinite(ms):
        return
    spans.append((_sanitize_span_name(name), max(0.0, ms)))


def get_timing_spans() -> dict[str, float]:
    """Return accumulated span durations in insertion order for the active request."""
    spans = _request_spans.get()
    if not spans:
        return {}
    totals: dict[str, float] = {}
    for name, duration_ms in spans:
        totals[name] = totals.get(name, 0.0) + duration_ms
    return totals


def format_server_timing(total_ms: float, spans: dict[str, float]) -> str:
    """Format total and span durations as a Server-Timing header value."""
    safe_total = max(0.0, float(total_ms)) if math.isfinite(float(total_ms)) else 0.0
    parts = [f"app;dur={safe_total:.1f}"]
    for name, duration_ms in spans.items():
        safe_name = _sanitize_span_name(name)
        if safe_name == "app":
            continue
        ms = float(duration_ms)
        if not math.isfinite(ms):
            continue
        parts.append(f"{safe_name};dur={max(0.0, ms):.1f}")
    return ", ".join(parts)


async def observability_middleware(
    request: Request,
    call_next: RequestResponseEndpoint,
) -> Response:
    """Attach X-Request-ID and Server-Timing headers and emit one JSON request log."""
    request_id = _resolve_request_id(request.headers.get("x-request-id"))
    token = _request_spans.set([])
    start = time.perf_counter()
    status_code = 500
    error_type: str | None = None
    try:
        response = await call_next(request)
        status_code = response.status_code
    except Exception as exc:
        status_code = 500
        error_type = type(exc).__name__
        response = JSONResponse(
            status_code=500,
            content={"detail": "internal server error"},
        )
    finally:
        duration_ms = round((time.perf_counter() - start) * 1000.0, 3)
        spans = get_timing_spans()
        _request_spans.reset(token)

    response.headers["X-Request-ID"] = request_id
    response.headers["Server-Timing"] = format_server_timing(duration_ms, spans)
    log_entry: dict[str, Any] = {
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status": status_code,
        "duration_ms": duration_ms,
    }
    if error_type is not None:
        log_entry["error_type"] = error_type
    REQUEST_LOGGER.info(json.dumps(log_entry))
    return response


def register_observability_middleware(app: FastAPI) -> None:
    """Register HTTP request logging and Server-Timing middleware on the FastAPI app."""
    app.middleware("http")(observability_middleware)


def _validate_rate(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Invalid MODEL_PRICING_JSON rate for {label}: expected number")
    rate = float(value)
    if not math.isfinite(rate) or rate < 0:
        raise ValueError(
            f"Invalid MODEL_PRICING_JSON rate for {label}: expected finite non-negative number"
        )
    return rate


def load_model_pricing(raw_json: str | None = None) -> dict[str, tuple[float, float]]:
    """Parse per-1M-token (input, output) USD rates from raw_json or MODEL_PRICING_JSON."""
    raw = os.getenv("MODEL_PRICING_JSON") if raw_json is None else raw_json
    if raw is None or not raw.strip():
        return dict(DEFAULT_MODEL_PRICING_PER_1M)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid MODEL_PRICING_JSON: {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("Invalid MODEL_PRICING_JSON: expected top-level JSON object")

    pricing: dict[str, tuple[float, float]] = {}
    for model_name, entry in parsed.items():
        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("Invalid MODEL_PRICING_JSON: model name must be a non-empty string")
        clean_name = model_name.strip()
        if isinstance(entry, dict):
            if "input" not in entry or "output" not in entry:
                raise ValueError(
                    f"Invalid MODEL_PRICING_JSON entry for {clean_name}: requires input and output"
                )
            input_raw, output_raw = entry["input"], entry["output"]
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            input_raw, output_raw = entry[0], entry[1]
        else:
            raise ValueError(
                f"Invalid MODEL_PRICING_JSON entry for {clean_name}: expected {{input, output}} or [input, output]"
            )
        pricing[clean_name] = (
            _validate_rate(input_raw, f"{clean_name}.input"),
            _validate_rate(output_raw, f"{clean_name}.output"),
        )
    return pricing


def _dedupe_models(models: list[str]) -> list[str]:
    return list(dict.fromkeys(m.strip() for m in models if m and m.strip()))


def estimate_cost_usd(
    models: list[str],
    prompt_tokens: int,
    completion_tokens: int,
    pricing: dict[str, tuple[float, float]] | None = None,
) -> Decimal | None:
    """Estimate USD cost for combined token counts, or None when rate is unknown/ambiguous."""
    unique_models = _dedupe_models(models)
    if not unique_models:
        return None

    price_map = load_model_pricing() if pricing is None else pricing
    rates: list[tuple[float, float]] = []
    for model in unique_models:
        if model not in price_map:
            return None
        rate = price_map[model]
        if rate not in rates:
            rates.append(rate)

    if len(rates) != 1:
        return None

    input_rate, output_rate = rates[0]
    in_tokens = Decimal(max(0, int(prompt_tokens)))
    out_tokens = Decimal(max(0, int(completion_tokens)))
    total = (in_tokens * Decimal(str(input_rate)) + out_tokens * Decimal(str(output_rate))) / _ONE_MILLION
    return total.quantize(_SIX_PLACES, rounding=ROUND_HALF_UP)


def record_ingest_run(
    conn: psycopg.Connection,
    *,
    card_id: str | UUID,
    source_id: str | UUID | None,
    models: list[str],
    prompt_tokens: int,
    completion_tokens: int,
    duration_ms: int,
    facts_extracted: int,
    facts_verified: int,
    pricing: dict[str, tuple[float, float]] | None = None,
) -> str | None:
    """Insert an ingest_runs row inside the caller's transaction when migration 0004 exists."""
    if not has_v4_schema(conn):
        return None

    clean_models = _dedupe_models(models)
    estimated_usd = estimate_cost_usd(
        clean_models,
        prompt_tokens,
        completion_tokens,
        pricing=pricing,
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingest_runs (
                card_id,
                source_id,
                models,
                prompt_tokens,
                completion_tokens,
                estimated_usd,
                duration_ms,
                facts_extracted,
                facts_verified
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                card_id,
                source_id,
                clean_models,
                max(0, int(prompt_tokens)),
                max(0, int(completion_tokens)),
                estimated_usd,
                max(0, int(duration_ms)),
                max(0, int(facts_extracted)),
                max(0, int(facts_verified)),
            ),
        )
        row = cur.fetchone()
    return str(row[0]) if row is not None else None
