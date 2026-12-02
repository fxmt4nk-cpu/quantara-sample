"""Factory for configuring PostgreSQL-backed AlphaFactoryWorker with runtime key injection.

Provides explicit bootstrap path for production worker startup while preserving
safe in-memory defaults for tests.
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine

from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.key_provider import EnvironmentKeyProvider, KeyProvider
from quantara.factory.persistence import PostgresJobLeaseManager
from quantara.factory.worker import AlphaFactoryWorker, JobLeaseManager, KillSwitch

__all__ = [
    "create_durable_worker",
    "create_memory_worker",
]


def create_durable_worker(
    worker_id: str,
    database_url: str | None = None,
    key_provider: KeyProvider | None = None,
    kill_switch_sentinel: Path | None = None,
) -> AlphaFactoryWorker:
    """Create AlphaFactoryWorker with PostgreSQL persistence and runtime key injection.
    
    Production bootstrap path for durable worker with ADR-15 holdout isolation.
    
    Args:
        worker_id: Unique worker identifier
        database_url: PostgreSQL connection string; defaults to QUANTARA_DATABASE_URL env var
        key_provider: Key resolution strategy; defaults to EnvironmentKeyProvider
        kill_switch_sentinel: Optional kill switch file path
    
    Returns:
        Configured AlphaFactoryWorker with PostgreSQL lease manager
    
    Raises:
        ValueError: If database_url not provided and QUANTARA_DATABASE_URL unset
        KeyError: If required environment keys missing (QUANTARA_RESEARCH_KEY, QUANTARA_JUDGE_KEY)
    """
    db_url = database_url or os.environ.get("QUANTARA_DATABASE_URL")
    if not db_url:
        raise ValueError(
            "Database URL required: provide database_url parameter or set QUANTARA_DATABASE_URL"
        )
    
    engine = create_engine(db_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
    key_prov = key_provider or EnvironmentKeyProvider()
    lease_manager = PostgresJobLeaseManager(engine, key_prov)
    cycle_runner = AlphaFactoryCycleRunner()
    kill_switch = KillSwitch(sentinel_path=kill_switch_sentinel)
    
    return AlphaFactoryWorker(
        worker_id=worker_id,
        lease_manager=lease_manager,
        cycle_runner=cycle_runner,
        kill_switch=kill_switch,
    )


def create_memory_worker(
    worker_id: str = "test_worker",
    kill_switch_sentinel: Path | None = None,
) -> AlphaFactoryWorker:
    """Create AlphaFactoryWorker with in-memory lease manager for tests.
    
    Safe default for unit tests and local development without database setup.
    
    Args:
        worker_id: Unique worker identifier
        kill_switch_sentinel: Optional kill switch file path
    
    Returns:
        Configured AlphaFactoryWorker with in-memory lease manager
    """
    lease_manager = JobLeaseManager()
    cycle_runner = AlphaFactoryCycleRunner()
    kill_switch = KillSwitch(sentinel_path=kill_switch_sentinel)
    
    return AlphaFactoryWorker(
        worker_id=worker_id,
        lease_manager=lease_manager,
        cycle_runner=cycle_runner,
        kill_switch=kill_switch,
    )
