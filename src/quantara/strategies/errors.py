"""Domain errors for strategy specifications and DSL parsing (Phase 5, ADR-11)."""

from __future__ import annotations

__all__ = [
    "CompileError",
    "DSLEvaluationError",
    "DSLParseError",
    "ForbiddenFieldError",
    "InvalidFeatureRefError",
    "SchemaValidationError",
    "StrategyCompilationError",
    "StrategyError",
    "StrategySpecError",
]


class StrategyError(Exception):
    """Base exception for all strategy-related errors."""


class StrategySpecError(StrategyError):
    """Base exception for strategy specification validation errors."""


class StrategyCompilationError(StrategySpecError):
    """Raised when compilation or structural validation of a strategy specification fails."""


class CompileError(StrategyCompilationError):
    """Typed COMPILE_ERROR raised when a condition, threshold, or feature is unresolvable."""


class SchemaValidationError(StrategySpecError):
    """Raised when StrategySpec JSON fails structural schema validation."""


class ForbiddenFieldError(StrategySpecError):
    """Raised when StrategySpec contains prohibited fields (e.g. target return, code)."""


class InvalidFeatureRefError(StrategySpecError):
    """Raised when a feature reference in StrategySpec is malformed or invalid."""


class DSLParseError(StrategyError):
    """Raised when signal DSL definition cannot be parsed or contains invalid syntax."""


class DSLEvaluationError(StrategyError):
    """Raised when evaluating signal DSL encounters an unrecoverable runtime condition."""
