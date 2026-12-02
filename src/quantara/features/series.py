"""Decimal-native series primitives for the feature engine (TASK-011).

Every indicator in :mod:`quantara.features` inherits three invariants, and
they are enforced here rather than in each function:

* **Exact arithmetic.** Observations are ``decimal.Decimal``. Binary ``float``
  is rejected because it cannot represent a decimal price exactly and would
  make a feature machine-dependent; ``bool`` is rejected even though it is an
  ``int`` subclass. All feature arithmetic runs inside :func:`feature_context`
  (precision 50, ``ROUND_HALF_EVEN``), so a hostile or careless ambient
  ``decimal`` context cannot change a result and the engine never mutates the
  caller's context.
* **Missing stays missing.** ``None`` means "no observation". It is never
  filled, interpolated or replaced with zero (hard rule 11). A window
  containing one yields ``None``; a recursive chain that hits one restarts.
* **Forward fold.** Output at index *i* depends only on inputs ``[0..i]``,
  which is what makes look-ahead structurally impossible. The property is
  proved in ``tests/test_features_determinism.py``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

__all__ = [
    "DECIMAL_PRECISION",
    "Series",
    "coerce_series",
    "feature_context",
    "require_decimal",
    "require_period",
    "to_decimal",
]

#: Documented precision boundary: 50 significant digits, ROUND_HALF_EVEN.
DECIMAL_PRECISION = 50

#: A feature input or output: positional, ``None`` means "no observation".
Series = tuple[Decimal | None, ...]


@contextmanager
def feature_context() -> Iterator[Context]:
    """Run one computation in an isolated, pinned ``decimal`` context.

    ``localcontext`` copies the ambient context, so the caller's precision and
    rounding are restored on exit no matter what happens inside the block.
    """
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        yield ctx


def _as_decimal(value: object, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise TypeError(f"{label} must be decimal.Decimal or int, got {type(value).__name__}")
    result = value if isinstance(value, Decimal) else Decimal(value)
    if not result.is_finite():
        raise ValueError(f"{label} must be finite, got {result}")
    return result


def to_decimal(value: object, *, field: str, index: int) -> Decimal:
    """Validate one observation and return it as an exact ``Decimal``."""
    return _as_decimal(value, f"{field}[{index}]")


def require_decimal(value: object, *, field: str) -> Decimal:
    """Validate a scalar feature parameter (exact, finite ``Decimal``)."""
    return _as_decimal(value, field)


def coerce_series(values: Sequence[Decimal | None], *, field: str = "values") -> Series:
    """Validate every observation of an input series, preserving the gaps."""
    return tuple(
        None if value is None else to_decimal(value, field=field, index=index)
        for index, value in enumerate(values)
    )


def require_period(period: int, *, name: str = "period") -> int:
    """Validate a window length: it must be a positive ``int``."""
    if isinstance(period, bool) or not isinstance(period, int):
        raise TypeError(f"{name} must be an int, got {type(period).__name__}")
    if period < 1:
        raise ValueError(f"{name} must be a positive integer, got {period}")
    return period
