"""Unit tests for database DSN resolution (no hardcoded credentials)."""

import pytest

from database import build_database_url


def test_database_url_wins_verbatim():
    env = {
        "DATABASE_URL": "sqlite:///:memory:",
        "POSTGRES_PASSWORD": "ignored",
        "POSTGRES_HOST": "ignored",
    }
    assert build_database_url(env) == "sqlite:///:memory:"


def test_builds_from_postgres_parts_and_quotes_credentials():
    env = {
        "POSTGRES_USER": "app user",
        "POSTGRES_PASSWORD": "p@ss:/word",
        "POSTGRES_HOST": "db.internal",
        "POSTGRES_PORT": "6543",
        "POSTGRES_DB": "agora_test",
    }
    url = build_database_url(env)
    assert url == ("postgresql://app+user:p%40ss%3A%2Fword@db.internal:6543/agora_test")
    # The raw password must never leak into the URL unquoted.
    assert "p@ss" not in url


def test_optional_parts_have_defaults():
    url = build_database_url({"POSTGRES_PASSWORD": "secret"})
    assert url == "postgresql://postgres:secret@localhost:5432/agora"


def test_missing_url_and_password_raises():
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        build_database_url({})
