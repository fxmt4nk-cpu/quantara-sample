"""Provider-neutral ingestion failure taxonomy."""

from __future__ import annotations

from enum import StrEnum


class IngestionErrorCategory(StrEnum):
    INVALID_REQUEST = "invalid_request"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    MAPPING_ERROR = "mapping_error"
    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    RATE_LIMIT = "rate_limit"
    TRANSIENT_PROVIDER = "transient_provider"
    PROVIDER_DATA_ERROR = "provider_data_error"
    PAGINATION_ERROR = "pagination_error"
    CHECKPOINT_ERROR = "checkpoint_error"
    STORAGE_ERROR = "storage_error"
    DATABASE_ERROR = "database_error"
    UNKNOWN = "unknown"


_RETRYABLE = frozenset(
    {
        IngestionErrorCategory.RATE_LIMIT,
        IngestionErrorCategory.TRANSIENT_PROVIDER,
    }
)


class IngestionError(RuntimeError):
    """A classified, provider-neutral ingestion failure."""

    def __init__(
        self,
        category: IngestionErrorCategory,
        message: str,
        *,
        retryable: bool | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        if retry_after_seconds is not None and retry_after_seconds < 0:
            raise ValueError("retry_after_seconds must be non-negative")
        self.category = IngestionErrorCategory(category)
        self.retryable = self.category in _RETRYABLE if retryable is None else retryable
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class IngestionFailure(RuntimeError):
    """Raised after a run has been marked failed, retaining its classified cause."""

    def __init__(
        self,
        run_id: str,
        category: IngestionErrorCategory,
        message: str,
    ) -> None:
        self.run_id = run_id
        self.category = category
        super().__init__(message)
