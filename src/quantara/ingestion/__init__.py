"""Provider-neutral historical ingestion orchestration."""

from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
    IngestionFailure,
)
from quantara.ingestion.protocols import (
    HistoricalPage,
    HistoricalProvider,
    IngestionCapabilities,
    MappingResolution,
)
from quantara.ingestion.service import (
    IngestionEvent,
    IngestionResult,
    IngestionService,
)

__all__ = [
    "HistoricalPage",
    "HistoricalProvider",
    "IngestionCapabilities",
    "MappingResolution",
    "IngestionError",
    "IngestionErrorCategory",
    "IngestionFailure",
    "IngestionEvent",
    "IngestionResult",
    "IngestionService",
]
