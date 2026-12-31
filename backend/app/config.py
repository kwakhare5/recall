from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from app.groq import GROQ_CHAT_URL

DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


@dataclass(frozen=True)
class Settings:
    database_url: str
    groq_api_key: str
    gemini_api_key: str
    gemini_chat_api_key: str | None = None
    chat_api_url: str = GROQ_CHAT_URL
    github_token: str | None = None
    extraction_model: str | None = None
    judgment_model: str | None = None
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 1536
    extract_batch_size: int = 2
    extract_max_chunk_chars: int = 8000
    extract_context_window: int = 0
    enable_quote_repair: bool = False
    enable_hybrid_rrf: bool = False
    rrf_lane_boost: float = 0.0
    frontier_model: str | None = None
    frontier_api_key: str | None = None
    frontier_api_url: str | None = None
    chat_max_tokens: int | None = None
    chat_reasoning_effort: str | None = None
    cors_origins: tuple[str, ...] = ("http://localhost:3000",)
    recall_api_key: str | None = None
    auth_required_for_reads: bool = False
    proposal_signing_secret: str | None = None
    proposal_token_ttl_seconds: int = 3600
    rate_limit_ingest_per_min: int = 10
    rate_limit_write_per_min: int = 60
    rate_limit_read_per_min: int = 120
    trust_proxy_hops: int = 0

    @property
    def chat_api_key(self) -> str:
        return self.gemini_chat_api_key or self.groq_api_key


def _parse_cors_origins(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ("http://localhost:3000",)
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins or ("http://localhost:3000",)


def _parse_positive_int(name: str, default: str | None = None) -> int | None:
    raw = os.getenv(name, "" if default is None else default).strip()
    if not raw and default is None:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be positive")
    return value


def _parse_non_negative_int(name: str, default: str = "0") -> int:
    raw = os.getenv(name, default).strip()
    if not raw:
        raw = default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < 0:
        raise RuntimeError(f"{name} must be non-negative")
    return value


def _parse_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise RuntimeError(f"{name} must be a boolean (true/false)")


def _parse_non_negative_float(name: str, default: str = "0.0") -> float:
    raw = os.getenv(name, default).strip()
    if not raw:
        raw = default
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc
    if value < 0.0:
        raise RuntimeError(f"{name} must be non-negative")
    return value


def load_settings(env_file: Path | None = DEFAULT_ENV_PATH) -> Settings:
    """Load runtime configuration and fail loudly if required secrets are missing."""
    if env_file is not None and env_file.exists():
        load_dotenv(env_file, override=False)

    database_url = os.getenv("DATABASE_URL", "").strip()
    groq_api_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_chat_api_key = os.getenv("GEMINI_CHAT_API_KEY", "").strip() or None
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    extraction_model = os.getenv("EXTRACTION_MODEL", "").strip() or None

    missing: list[str] = []
    if not database_url:
        missing.append("DATABASE_URL")
    if not groq_api_key and not gemini_chat_api_key:
        missing.append("GEMINI_CHAT_API_KEY or GROQ_API_KEY")
    if not gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if not extraction_model:
        missing.append("EXTRACTION_MODEL")
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    embedding_dim = _parse_positive_int("EMBEDDING_DIM", "1536")
    extract_batch_size = _parse_positive_int("EXTRACTION_BATCH_SIZE", "2")
    extract_max_chunk_chars = _parse_positive_int("EXTRACT_MAX_CHUNK_CHARS", "8000")
    extract_context_window = _parse_non_negative_int("EXTRACT_CONTEXT_WINDOW", "0")
    enable_quote_repair = _parse_bool("ENABLE_QUOTE_REPAIR", False)
    enable_hybrid_rrf = _parse_bool("ENABLE_HYBRID_RRF", False)
    rrf_lane_boost = _parse_non_negative_float("RRF_LANE_BOOST", "0.0")
    frontier_model = os.getenv("FRONTIER_MODEL", "").strip() or None
    frontier_api_key = os.getenv("FRONTIER_API_KEY", "").strip() or None
    frontier_api_url = os.getenv("FRONTIER_API_URL", "").strip() or None
    chat_max_tokens = _parse_positive_int("CHAT_MAX_TOKENS")
    assert embedding_dim is not None and extract_batch_size is not None and extract_max_chunk_chars is not None

    chat_reasoning_effort = os.getenv("CHAT_REASONING_EFFORT", "").strip() or None
    recall_api_key = os.getenv("RECALL_API_KEY", "").strip() or None
    auth_required_for_reads = _parse_bool("AUTH_REQUIRED_FOR_READS", False)
    proposal_signing_secret = os.getenv("PROPOSAL_SIGNING_SECRET", "").strip() or None
    proposal_token_ttl_seconds = _parse_positive_int("PROPOSAL_TOKEN_TTL_SECONDS", "3600")
    rate_limit_ingest_per_min = _parse_positive_int("RATE_LIMIT_INGEST_PER_MIN", "10")
    rate_limit_write_per_min = _parse_positive_int("RATE_LIMIT_WRITE_PER_MIN", "60")
    rate_limit_read_per_min = _parse_positive_int("RATE_LIMIT_READ_PER_MIN", "120")
    trust_proxy_hops = _parse_non_negative_int("TRUST_PROXY_HOPS", "0")
    assert (
        proposal_token_ttl_seconds is not None
        and rate_limit_ingest_per_min is not None
        and rate_limit_write_per_min is not None
        and rate_limit_read_per_min is not None
    )

    chat_api_url = os.getenv("CHAT_API_URL", "").strip() or GROQ_CHAT_URL
    github_token = os.getenv("GITHUB_TOKEN", "").strip() or None
    judgment_model = os.getenv("JUDGMENT_MODEL", "").strip() or extraction_model
    embedding_model = os.getenv("EMBEDDING_MODEL", "").strip() or "gemini-embedding-001"

    return Settings(
        database_url=database_url,
        groq_api_key=groq_api_key,
        gemini_api_key=gemini_api_key,
        gemini_chat_api_key=gemini_chat_api_key,
        chat_api_url=chat_api_url,
        github_token=github_token,
        extraction_model=extraction_model,
        judgment_model=judgment_model,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        extract_batch_size=extract_batch_size,
        extract_max_chunk_chars=extract_max_chunk_chars,
        extract_context_window=extract_context_window,
        enable_quote_repair=enable_quote_repair,
        enable_hybrid_rrf=enable_hybrid_rrf,
        rrf_lane_boost=rrf_lane_boost,
        frontier_model=frontier_model,
        frontier_api_key=frontier_api_key,
        frontier_api_url=frontier_api_url,
        chat_max_tokens=chat_max_tokens,
        chat_reasoning_effort=chat_reasoning_effort,
        cors_origins=_parse_cors_origins(os.getenv("CORS_ORIGINS")),
        recall_api_key=recall_api_key,
        auth_required_for_reads=auth_required_for_reads,
        proposal_signing_secret=proposal_signing_secret,
        proposal_token_ttl_seconds=proposal_token_ttl_seconds,
        rate_limit_ingest_per_min=rate_limit_ingest_per_min,
        rate_limit_write_per_min=rate_limit_write_per_min,
        rate_limit_read_per_min=rate_limit_read_per_min,
        trust_proxy_hops=trust_proxy_hops,
    )
