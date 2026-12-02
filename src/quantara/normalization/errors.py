"""Structured deterministic normalization failures."""

from __future__ import annotations

from enum import StrEnum

from quantara.normalization.types import NormalizationTrace


class NormalizationErrorCode(StrEnum):
    INVALID_TIMESTAMP = "invalid_timestamp"
    AMBIGUOUS_TIMESTAMP = "ambiguous_timestamp"
    INVALID_DECIMAL = "invalid_decimal"
    UNREPRESENTABLE_DECIMAL = "unrepresentable_decimal"
    INVALID_TIMEFRAME = "invalid_timeframe"
    UNKNOWN_FIELD_MAPPING = "unknown_field_mapping"
    MISSING_REQUIRED_FIELD = "missing_required_field"
    INVALID_OHLC = "invalid_ohlc"
    UNKNOWN_VOLUME_UNIT = "unknown_volume_unit"
    MISSING_INSTRUMENT_SPEC = "missing_instrument_spec"
    INVALID_INSTRUMENT_SPEC = "invalid_instrument_spec"
    INVALID_PROVIDER_MAPPING = "invalid_provider_mapping"
    INVALID_OBSERVATION = "invalid_observation"


class NormalizationError(ValueError):
    """A normalization failure with a stable machine-readable category."""

    def __init__(
        self,
        code: NormalizationErrorCode,
        message: str,
        *,
        field_name: str | None = None,
        trace: NormalizationTrace | None = None,
    ) -> None:
        self.code = NormalizationErrorCode(code)
        self.field_name = field_name
        self.trace = trace
        super().__init__(message)
