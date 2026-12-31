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
    chat_max_tokens: int | None = None
    chat_reasoning_effort: str | None = None
    cors_origins: tuple[str, ...] = ("http://localhost:3000",)

    @property
    def chat_api_key(self) -> str:
        return self.gemini_chat_api_key or self.groq_api_key


def _parse_cors_origins(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ("http://localhost:3000",)
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins or ("http://localhost:3000",)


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

    raw_dim = os.getenv("EMBEDDING_DIM", "1536").strip()
    try:
        embedding_dim = int(raw_dim)
    except ValueError as exc:
        raise RuntimeError("EMBEDDING_DIM must be an integer") from exc
    if embedding_dim <= 0:
        raise RuntimeError("EMBEDDING_DIM must be positive")

    raw_extract_batch_size = os.getenv("EXTRACTION_BATCH_SIZE", "2").strip()
    try:
        extract_batch_size = int(raw_extract_batch_size)
    except ValueError as exc:
        raise RuntimeError("EXTRACTION_BATCH_SIZE must be an integer") from exc
    if extract_batch_size <= 0:
        raise RuntimeError("EXTRACTION_BATCH_SIZE must be positive")

    raw_extract_max_chunk_chars = os.getenv("EXTRACT_MAX_CHUNK_CHARS", "8000").strip()
    try:
        extract_max_chunk_chars = int(raw_extract_max_chunk_chars)
    except ValueError as exc:
        raise RuntimeError("EXTRACT_MAX_CHUNK_CHARS must be an integer") from exc
    if extract_max_chunk_chars <= 0:
        raise RuntimeError("EXTRACT_MAX_CHUNK_CHARS must be positive")

    raw_chat_max_tokens = os.getenv("CHAT_MAX_TOKENS", "").strip()
    chat_max_tokens: int | None = None
    if raw_chat_max_tokens:
        try:
            chat_max_tokens = int(raw_chat_max_tokens)
        except ValueError as exc:
            raise RuntimeError("CHAT_MAX_TOKENS must be an integer") from exc
        if chat_max_tokens <= 0:
            raise RuntimeError("CHAT_MAX_TOKENS must be positive")

    chat_reasoning_effort = os.getenv("CHAT_REASONING_EFFORT", "").strip() or None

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
        chat_max_tokens=chat_max_tokens,
        chat_reasoning_effort=chat_reasoning_effort,
        cors_origins=_parse_cors_origins(os.getenv("CORS_ORIGINS")),
    )
