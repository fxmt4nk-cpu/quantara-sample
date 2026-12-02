"""Development-only PostgreSQL connection configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url


class DatabaseConfigurationError(ValueError):
    """Raised when database configuration is missing or unsafe for development."""


class DatabaseHealthError(RuntimeError):
    """Raised when the configured database is not healthy or supported."""


@dataclass(frozen=True)
class DatabaseHealth:
    database: str
    server_version: str


def database_url(environ: Mapping[str, str] | None = None) -> URL:
    """Return an explicit local PostgreSQL URL; non-local hosts are rejected."""
    environment = os.environ if environ is None else environ
    configured_url = environment.get("QUANTARA_DATABASE_URL")
    if not configured_url:
        raise DatabaseConfigurationError("QUANTARA_DATABASE_URL must be set explicitly")

    try:
        url = make_url(configured_url)
    except Exception as error:
        raise DatabaseConfigurationError("QUANTARA_DATABASE_URL is invalid") from error

    if url.drivername != "postgresql+psycopg":
        raise DatabaseConfigurationError("Only PostgreSQL via psycopg is supported")
    if url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise DatabaseConfigurationError("Development connections must target localhost")
    if url.database not in {"quantara_dev", "quantara_test"}:
        raise DatabaseConfigurationError("Development database name is not allowed")
    return url


def create_database_engine(environ: Mapping[str, str] | None = None) -> Engine:
    """Create a pooled PostgreSQL engine for the explicitly configured local database."""
    return create_engine(database_url(environ), pool_pre_ping=True)


def check_database(engine: Engine) -> DatabaseHealth:
    """Verify connectivity and the required PostgreSQL major version."""
    try:
        with engine.connect() as connection:
            database, version_number = connection.execute(
                text("SELECT current_database(), current_setting('server_version_num')::integer")
            ).one()
    except Exception as error:
        raise DatabaseHealthError("PostgreSQL health check failed") from error

    major_version = version_number // 10_000
    if major_version != 18:
        raise DatabaseHealthError(f"PostgreSQL 18 is required; found major version {major_version}")
    return DatabaseHealth(database=database, server_version=f"{major_version}")
