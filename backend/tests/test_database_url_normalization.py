"""Focused tests for PostgreSQL psycopg v3 DATABASE_URL normalization."""

import pytest

from app.config import Settings, normalize_database_url, settings
from app.db.session import create_db_engine, require_database_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "postgresql://user:pass%401@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
            "postgresql+psycopg://user:pass%401@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
        ),
        (
            "postgres://user:pass%401@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
            "postgresql+psycopg://user:pass%401@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
        ),
        (
            "POSTGRESQL://User:Pass@host.example:5432/mydb?sslmode=require&application_name=app",
            "postgresql+psycopg://User:Pass@host.example:5432/mydb?sslmode=require&application_name=app",
        ),
        (
            "postgresql+psycopg://user:pass@host.example:5432/mydb?sslmode=require",
            "postgresql+psycopg://user:pass@host.example:5432/mydb?sslmode=require",
        ),
        (
            "  postgres://user:pass@host.example:5432/mydb?sslmode=require  ",
            "postgresql+psycopg://user:pass@host.example:5432/mydb?sslmode=require",
        ),
        (
            "sqlite:///C:/tmp/test.db",
            "sqlite:///C:/tmp/test.db",
        ),
    ],
)
def test_normalize_database_url(raw: str, expected: str):
    assert normalize_database_url(raw) == expected


def test_settings_effective_database_url_normalizes_and_preserves_ssl():
    cfg = Settings(
        _env_file=None,
        grs_db_mode="auto",
        database_url="postgresql://user:secret@host.example:5432/postgres?sslmode=require",
    )
    assert (
        cfg.effective_database_url
        == "postgresql+psycopg://user:secret@host.example:5432/postgres?sslmode=require"
    )


def test_require_database_url_normalizes_override_and_settings(monkeypatch: pytest.MonkeyPatch):
    assert (
        require_database_url("postgres://u:p@host.example:5432/db?sslmode=require")
        == "postgresql+psycopg://u:p@host.example:5432/db?sslmode=require"
    )
    monkeypatch.setattr(settings, "grs_db_mode", "auto")
    monkeypatch.setattr(
        settings,
        "database_url",
        "postgresql://u:p@host.example:5432/db?sslmode=require",
    )
    assert (
        require_database_url()
        == "postgresql+psycopg://u:p@host.example:5432/db?sslmode=require"
    )


def test_create_db_engine_uses_psycopg_v3_not_psycopg2():
    # SQLAlchemy builds the dialect/driver lazily without opening a network connection.
    engine = create_db_engine(
        "postgresql://u:p@host.example:5432/postgres?sslmode=require"
    )
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.url.query.get("sslmode") == "require"
    finally:
        engine.dispose()
