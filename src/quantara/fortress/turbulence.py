"""FinRL Multi-Asset Financial Turbulence Index (Phase 6 / ADR-18).

Implements the Mahalanobis distance metric across core cross-asset returns:
    d_t = (y_t - mu)^T Sigma^-1 (y_t - mu)

Detects non-linear systemic stress and correlation breakdown across
Forex, Metals, and Crypto. Triggers TURBULENCE_THROTTLE (50% lot downscaling)
or hard entry lockouts during black swan liquidity shocks.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_CORE_ASSETS: tuple[str, ...] = ("EURUSD", "GBPUSD", "XAUUSD", "BTCUSD")


@dataclass(frozen=True)
class TurbulenceEvaluation:
    """Snapshot of multi-asset turbulence metrics."""

    turbulence_value: Decimal
    is_throttled: bool
    is_critical: bool
    risk_multiplier: Decimal
    evaluated_at: datetime


class TurbulenceCalculator:
    """Computes Mahalanobis distance covariance turbulence across asset returns."""

    def __init__(
        self,
        assets: tuple[str, ...] = DEFAULT_CORE_ASSETS,
        lookback_window: int = 60,
        warning_threshold: Decimal = Decimal("9.5"),  # Approx chi-sq 95% for k=4
        critical_threshold: Decimal = Decimal("13.3"),  # Approx chi-sq 99% for k=4
    ) -> None:
        if len(assets) < 2:
            raise ValueError("TurbulenceCalculator requires at least 2 assets")
        if lookback_window < 10:
            raise ValueError("lookback_window must be at least 10 observations")

        self.assets = tuple(sym.upper().replace("/", "") for sym in assets)
        self.k = len(self.assets)
        self.lookback_window = lookback_window
        self.warning_threshold = warning_threshold
        self.critical_threshold = critical_threshold

        self._history: deque[dict[str, float]] = deque(maxlen=lookback_window)
        self._last_prices: dict[str, Decimal] = {}
        self._latest_turbulence: Decimal = Decimal("0.0")

    def record_price(
        self,
        symbol: str,
        price: Decimal,
        timestamp: datetime | None = None,
    ) -> Decimal | None:
        """Update price for symbol and compute return if previous price exists."""
        clean_sym = symbol.upper().replace("/", "")
        if clean_sym not in self.assets:
            return None

        prev_price = self._last_prices.get(clean_sym)
        self._last_prices[clean_sym] = price

        if prev_price is not None and prev_price > Decimal("0"):
            ret = float((price - prev_price) / prev_price)
            return Decimal(str(ret))
        return None

    def record_returns_vector(
        self,
        returns: Mapping[str, Decimal | float],
    ) -> Decimal:
        """Record return observations for the asset universe and update turbulence."""
        obs: dict[str, float] = {}
        for sym in self.assets:
            v = returns.get(sym) or returns.get(f"{sym[:3]}/{sym[3:]}") or 0.0
            obs[sym] = float(v)

        self._history.append(obs)
        return self.compute_turbulence(obs)

    def compute_turbulence(self, current_returns: Mapping[str, float] | None = None) -> Decimal:
        """Calculate Mahalanobis distance: d_t = (y - mu)^T Sigma^+ (y - mu)."""
        if len(self._history) < 15:
            # Insufficient warm-up history: return nominal zero turbulence
            self._latest_turbulence = Decimal("0.0")
            return self._latest_turbulence

        # Build matrix of historical returns: shape (N, k)
        matrix = np.array(
            [[row.get(sym, 0.0) for sym in self.assets] for row in self._history],
            dtype=np.float64,
        )

        mu = np.mean(matrix, axis=0)
        cov = np.cov(matrix, rowvar=False)

        # Regularize diagonal to avoid singular matrices during low volatility
        reg_cov = cov + 1e-7 * np.eye(self.k)
        inv_cov = np.linalg.pinv(reg_cov)

        if current_returns is not None:
            y = np.array([current_returns.get(sym, 0.0) for sym in self.assets], dtype=np.float64)
        else:
            y = matrix[-1]

        diff = y - mu
        dist_sq = float(np.dot(np.dot(diff.T, inv_cov), diff))
        # Ensure non-negative
        dist_sq = max(0.0, dist_sq)

        self._latest_turbulence = Decimal(str(round(dist_sq, 4)))
        return self._latest_turbulence

    def evaluate(self, now: datetime | None = None) -> TurbulenceEvaluation:
        """Evaluate current turbulence level and determine risk throttling."""
        val = self._latest_turbulence
        ts = now or datetime.now(UTC)

        is_crit = val >= self.critical_threshold
        is_warn = val >= self.warning_threshold

        if is_crit:
            mult = Decimal("0.0")  # Block new opening orders
        elif is_warn:
            mult = Decimal("0.5")  # Cut size 50%
        else:
            mult = Decimal("1.0")

        return TurbulenceEvaluation(
            turbulence_value=val,
            is_throttled=is_warn,
            is_critical=is_crit,
            risk_multiplier=mult,
            evaluated_at=ts,
        )

    def is_critical(self) -> tuple[bool, Decimal]:
        """Return True and turbulence value if critical threshold breached."""
        eval_res = self.evaluate()
        return eval_res.is_critical, eval_res.turbulence_value

    def get_sizing_multiplier(self) -> Decimal:
        """Return lot sizing risk multiplier (1.0, 0.5, or 0.0)."""
        return self.evaluate().risk_multiplier
