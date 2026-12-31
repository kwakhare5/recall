from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, load_settings
from app.main import create_app


def _test_settings() -> Settings:
    return Settings(
        database_url="postgresql://user:pass@localhost:5432/recall",
        groq_api_key="test-groq-key",
        gemini_api_key="test-gemini-key",
    )


def test_load_settings_fails_loud_when_required_env_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_CHAT_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)

    with pytest.raises(
        RuntimeError,
        match="DATABASE_URL, GEMINI_CHAT_API_KEY or GROQ_API_KEY, GEMINI_API_KEY, EXTRACTION_MODEL",
    ):
        load_settings(env_file=None)


def test_load_settings_fails_loud_without_leaking_values(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_url = "postgresql://supersecret:pw@example/db"
    monkeypatch.setenv("DATABASE_URL", secret_url)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_CHAT_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    with pytest.raises(RuntimeError) as exc_info:
        load_settings(env_file=None)

    assert "GEMINI_CHAT_API_KEY or GROQ_API_KEY" in str(exc_info.value)
    assert secret_url not in str(exc_info.value)


def test_load_settings_fails_loud_when_extraction_model_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/recall")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)

    with pytest.raises(RuntimeError, match="EXTRACTION_MODEL"):
        load_settings(env_file=None)


def test_health_returns_200_when_db_reachable() -> None:
    client = TestClient(create_app(settings=_test_settings(), db_ping=lambda: None))
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}


def test_health_returns_503_when_db_unreachable() -> None:
    def fail_ping() -> None:
        raise RuntimeError("connection refused")

    client = TestClient(create_app(settings=_test_settings(), db_ping=fail_ping))
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "db": "unreachable"}
