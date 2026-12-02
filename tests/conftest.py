"""Shared pytest fixtures: dedicated PostgreSQL integration engine with hard production isolation."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url

from quantara.database import database_url

PROD_DATABASE_NAME = "quantara_dev"
TEST_DATABASE_NAME = "quantara_test"
DEFAULT_TEST_DSN = "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_test"

def _is_prod_database(url_str: str) -> bool:
    """Return True if URL explicitly targets the production database name."""
    if not url_str:
        return False
    try:
        return make_url(url_str).database == PROD_DATABASE_NAME
    except Exception:
        return False


# Check caller environment BEFORE loading .env.test
_caller_url = os.environ.get("QUANTARA_DATABASE_URL", "")
if _is_prod_database(_caller_url):
    pytest.exit(
        f"CRITICAL PRODUCTION DATABASE GUARD: Test suite aborted because production database "
        f"'{PROD_DATABASE_NAME}' was detected in QUANTARA_DATABASE_URL. "
        f"Tests MUST use dedicated '{TEST_DATABASE_NAME}'.",
        returncode=1,
    )

# Automatically load .env.test for all test runs
_test_env = Path(__file__).resolve().parent.parent / ".env.test"
if _test_env.exists():
    load_dotenv(_test_env, override=True)
else:
    os.environ["QUANTARA_DATABASE_URL"] = DEFAULT_TEST_DSN
    os.environ["QUANTARA_TEST_DATABASE_URL"] = DEFAULT_TEST_DSN
    os.environ["QUANTARA_TEST_MIGRATION_URL"] = DEFAULT_TEST_DSN


def pytest_configure(config: pytest.Config) -> None:
    """Enforce strict production database isolation before any test runs."""
    current_url = os.environ.get("QUANTARA_DATABASE_URL", "")

    # Hard guard: if an explicit environment points to the production DSN, ABORT immediately
    if _is_prod_database(current_url):
        pytest.exit(
            f"CRITICAL PRODUCTION DATABASE GUARD: Test suite aborted because production database "
            f"'{PROD_DATABASE_NAME}' was detected in QUANTARA_DATABASE_URL. "
            f"Tests MUST use dedicated '{TEST_DATABASE_NAME}'.",
            returncode=1,
        )

    # Set default test database and migration URLs if not provided
    if not os.environ.get("QUANTARA_TEST_DATABASE_URL"):
        os.environ["QUANTARA_TEST_DATABASE_URL"] = DEFAULT_TEST_DSN
    if not os.environ.get("QUANTARA_TEST_MIGRATION_URL"):
        os.environ["QUANTARA_TEST_MIGRATION_URL"] = DEFAULT_TEST_DSN

    # Ensure QUANTARA_DATABASE_URL points to quantara_test during all test executions
    os.environ["QUANTARA_DATABASE_URL"] = os.environ["QUANTARA_TEST_DATABASE_URL"]


@pytest.fixture(scope="session", autouse=True)
def guard_test_database_isolation() -> Iterator[None]:
    """Ensure no test alters or connects to production database during the run."""
    current_url = os.environ.get("QUANTARA_DATABASE_URL", "")
    if _is_prod_database(current_url):
        pytest.fail(f"Production database '{PROD_DATABASE_NAME}' detected in active test session!")
    yield
    # Check again at teardown
    current_url = os.environ.get("QUANTARA_DATABASE_URL", "")
    if _is_prod_database(current_url):
        pytest.fail(f"Production database '{PROD_DATABASE_NAME}' detected at test teardown!")


@pytest.fixture(scope="session")
def postgres_engine() -> Iterator[Engine]:
    """Migrated engine for the dedicated local test database."""
    app_url_string = os.environ.get("QUANTARA_TEST_DATABASE_URL", DEFAULT_TEST_DSN)
    migration_url_string = os.environ.get("QUANTARA_TEST_MIGRATION_URL", DEFAULT_TEST_DSN)

    app_url = database_url({"QUANTARA_DATABASE_URL": app_url_string})
    migration_url = database_url({"QUANTARA_DATABASE_URL": migration_url_string})
    if app_url.database != TEST_DATABASE_NAME or migration_url.database != app_url.database:
        pytest.fail(f"Integration tests must use the dedicated {TEST_DATABASE_NAME} database")

    previous_url = os.environ.get("QUANTARA_DATABASE_URL")
    os.environ["QUANTARA_DATABASE_URL"] = migration_url.render_as_string(hide_password=False)
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        os.environ["QUANTARA_DATABASE_URL"] = previous_url or app_url_string

    engine = database_url({"QUANTARA_DATABASE_URL": app_url_string})
    test_engine = create_engine(engine, pool_pre_ping=True)
    try:
        yield test_engine
    finally:
        test_engine.dispose()
