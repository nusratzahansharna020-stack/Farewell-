"""Database URL composition: a password with URL-significant characters must work."""

import importlib
import os

import pytest

from app import db as db_module

PART_VARS = ("DATABASE_HOST", "DATABASE_USER", "DATABASE_PORT", "DATABASE_NAME", "DATABASE_PASSWORD", "DATABASE_SSLMODE")


@pytest.fixture
def clean_env(monkeypatch):
    for name in PART_VARS + ("DATABASE_URL",):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_url_is_assembled_from_parts_without_escaping(clean_env):
    clean_env.setenv("DATABASE_HOST", "aws-0-eu-west-1.pooler.supabase.com")
    clean_env.setenv("DATABASE_USER", "postgres.abcdefghijklmnop")
    clean_env.setenv("DATABASE_PORT", "6543")
    clean_env.setenv("DATABASE_PASSWORD", "SharnaFF@#123")  # raw: @ and # would break a hand-written URL

    url = db_module._url_from_parts()

    assert url.startswith("postgresql+psycopg://postgres.abcdefghijklmnop:")
    assert "@aws-0-eu-west-1.pooler.supabase.com:6543/postgres" in url
    assert "sslmode=require" in url
    # The password is percent-encoded in the rendered URL so it parses correctly.
    assert "SharnaFF%40%23123" in url

    from sqlalchemy.engine import make_url
    assert make_url(url).password == "SharnaFF@#123"
    assert make_url(url).port == 6543


def test_parts_take_precedence_over_a_url(clean_env):
    clean_env.setenv("DATABASE_URL", "sqlite:///./ignored.db")
    clean_env.setenv("DATABASE_HOST", "db.example.com")
    clean_env.setenv("DATABASE_PASSWORD", "plain-password")
    assert db_module._database_url().startswith("postgresql+psycopg://postgres:plain-password@db.example.com:5432/postgres")


def test_url_is_used_when_no_parts_are_given(clean_env):
    clean_env.setenv("DATABASE_URL", "postgresql://user:pw@db.example.com:5432/postgres")
    assert db_module._database_url() == "postgresql+psycopg://user:pw@db.example.com:5432/postgres"


def test_sqlite_fallback_still_works(clean_env):
    assert db_module._database_url().startswith("sqlite:///")
