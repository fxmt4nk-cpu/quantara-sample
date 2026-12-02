"""Portfolio-level correlation tracking, marginal contribution, and risk-parity optimization."""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "CorrelationCheckResult",
    "PortfolioSnapshot",
    "PortfolioCorrelationTracker",
    "RiskParityWeightsResult",
]

logger = logging.getLogger("quantara.factory.portfolio")


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Point-in-time portfolio metrics snapshot."""

    total_strategies: int
    portfolio_sharpe: Decimal
    mean_correlation: Decimal
    max_correlation: Decimal
    diversification_ratio: Decimal
    portfolio_cvar: Decimal = Decimal("0")


@dataclass(frozen=True)
class CorrelationCheckResult:
    """Result of checking a candidate strategy against existing portfolio."""

    is_accepted: bool
    max_correlation_with_existing: Decimal
    correlated_strategies: tuple[str, ...]
    incremental_sharpe: Decimal
    rejection_reason: str
    incremental_cvar: Decimal = Decimal("0")
    marginal_score: Decimal = Decimal("0")
    archetype_share: Decimal = Decimal("0")


@dataclass(frozen=True)
class RiskParityWeightsResult:
    """Result of risk parity portfolio weighting."""

    weights: dict[str, Decimal]
    volatilities: dict[str, Decimal]
    risk_contributions: dict[str, Decimal]
    portfolio_volatility: Decimal


class PortfolioCorrelationTracker:
    """Checks candidates using synchronized periodic returns, concentration caps, and risk parity."""

    def __init__(
        self,
        correlation_threshold: Decimal = Decimal("0.6"),
        min_trade_overlap: int = 10,
        periods_per_year: int = 252,
        max_archetype_share: Decimal = Decimal("0.30"),
        max_cvar_increase: Decimal | None = None,
        zero_pad_trades: bool = False,
    ) -> None:
        if not (Decimal("0") <= correlation_threshold <= Decimal("1")):
            raise ValueError("correlation_threshold must be between 0 and 1")
        if not (Decimal("0") < max_archetype_share <= Decimal("1")):
            raise ValueError("max_archetype_share must be between 0 and 1")
        if min_trade_overlap <= 0:
            raise ValueError("min_trade_overlap must be positive")
        if periods_per_year <= 0:
            raise ValueError("periods_per_year must be positive")
        self.correlation_threshold = correlation_threshold
        self.max_archetype_share = max_archetype_share
        self.max_cvar_increase = max_cvar_increase
        self.min_trade_overlap = min_trade_overlap
        self.periods_per_year = periods_per_year
        self.zero_pad_trades = zero_pad_trades
        # Mapping keys are timestamps; sequences retain compatibility and use positional indexes.
        self.strategy_returns: dict[str, dict[int, Decimal]] = {}
        self.strategy_sharpe: dict[str, Decimal] = {}
        self.strategy_metadata: dict[str, dict[str, str]] = {}

    def add_strategy(
        self,
        strategy_key: str,
        returns: Mapping[int, Decimal] | Sequence[Decimal],
        sharpe_ratio: Decimal | None = None,
        archetype: str | None = None,
        instrument: str | None = None,
        session: str | None = None,
    ) -> None:
        if not strategy_key:
            raise ValueError("strategy_key cannot be empty")
        points = self._normalize_returns(returns)
        if not points:
            raise ValueError("strategy returns cannot be empty")
        self.strategy_returns[strategy_key] = points
        self.strategy_sharpe[strategy_key] = (
            sharpe_ratio if sharpe_ratio is not None else self._sharpe(tuple(points.values()))
        )
        self.strategy_metadata[strategy_key] = {
            "archetype": archetype or "",
            "instrument": instrument or "",
            "session": session or "",
        }
        logger.info(
            "Added strategy '%s' to portfolio tracker (periods=%d, archetype=%s, instrument=%s, session=%s)",
            strategy_key,
            len(points),
            archetype,
            instrument,
            session,
        )

    def remove_strategy(self, strategy_key: str) -> None:
        self.strategy_returns.pop(strategy_key, None)
        self.strategy_sharpe.pop(strategy_key, None)
        self.strategy_metadata.pop(strategy_key, None)

    def check_candidate(
        self,
        candidate_key: str,
        candidate_returns: Mapping[int, Decimal] | Sequence[Decimal],
        candidate_sharpe: Decimal | None = None,
        candidate_archetype: str | None = None,
        candidate_instrument: str | None = None,
        candidate_session: str | None = None,
    ) -> CorrelationCheckResult:
        candidate = self._normalize_returns(candidate_returns)
        cand_sharpe = (
            candidate_sharpe
            if candidate_sharpe is not None
            else self._sharpe(tuple(candidate.values()))
        )
        cand_cvar = self._cvar(tuple(candidate.values()))

        if not self.strategy_returns:
            return CorrelationCheckResult(
                is_accepted=True,
                max_correlation_with_existing=Decimal("0"),
                correlated_strategies=(),
                incremental_sharpe=cand_sharpe,
                rejection_reason="",
                incremental_cvar=cand_cvar,
                marginal_score=cand_sharpe,
                archetype_share=Decimal("1.0"),
            )

        reasons: list[str] = []

        # 1. Archetype fleet share check
        # Cap any single archetype (e.g. ARLF/Asian) at a configurable share of the fleet (default 30%)
        archetype_share = Decimal("0")
        if candidate_archetype:
            clean_cand_arch = candidate_archetype.strip().upper()
            matching_count = sum(
                1
                for meta in self.strategy_metadata.values()
                if meta.get("archetype", "").strip().upper() == clean_cand_arch
            )
            total_projected = len(self.strategy_returns) + 1
            archetype_share = (
                Decimal(matching_count + 1) / Decimal(total_projected)
            ).quantize(Decimal("0.0001"))
            if (matching_count + 1 > 1) and (archetype_share > self.max_archetype_share):
                reasons.append(
                    f"archetype '{candidate_archetype}' fleet share ({archetype_share:.1%}) "
                    f"exceeds maximum allowed {self.max_archetype_share:.1%}"
                )

        # 2. Single instrument per session check
        if candidate_instrument and candidate_session:
            cand_inst_clean = (
                candidate_instrument.strip().upper().replace("/", "").replace("-", "")
            )
            cand_sess_clean = candidate_session.strip().upper()
            for strat_key, meta in self.strategy_metadata.items():
                inst_clean = (
                    meta.get("instrument", "").strip().upper().replace("/", "").replace("-", "")
                )
                sess_clean = meta.get("session", "").strip().upper()
                if (
                    inst_clean
                    and sess_clean
                    and inst_clean == cand_inst_clean
                    and (
                        sess_clean == cand_sess_clean
                        or sess_clean == "ALL"
                        or cand_sess_clean == "ALL"
                    )
                ):
                    reasons.append(
                        f"instrument '{candidate_instrument}' already active in session '{candidate_session}' "
                        f"(conflicts with enrolled strategy '{strat_key}')"
                    )
                    break

        # 3. Correlation checks
        correlations: dict[str, Decimal] = {}
        unassessed: list[str] = []
        for key, existing in self.strategy_returns.items():
            if key == candidate_key:
                # Never evaluate candidate against itself
                continue
            if self.zero_pad_trades:
                correlations[key] = self._compute_correlation_padded(candidate, existing)
            else:
                corr = self._compute_correlation(candidate, existing)
                if corr is None:
                    unassessed.append(key)
                else:
                    correlations[key] = corr

        max_correlation = max(correlations.values(), default=Decimal("0"))
        correlated = tuple(
            key for key, corr in correlations.items() if corr > self.correlation_threshold
        )

        if correlated:
            reasons.append(
                f"correlation exceeds {self.correlation_threshold} with {', '.join(correlated[:3])}"
            )
        if unassessed:
            reasons.append(f"insufficient aligned returns to assess {', '.join(unassessed[:3])}")

        # 4. Incremental portfolio Sharpe & CVaR contribution
        projected_strategies = {**self.strategy_returns, candidate_key: candidate}
        common_periods = set.intersection(
            *(set(points) for points in projected_strategies.values())
        )

        if len(common_periods) < self.min_trade_overlap:
            if self.zero_pad_trades:
                incremental_sharpe = cand_sharpe
                incremental_cvar = cand_cvar
                marginal_score = cand_sharpe
            else:
                reasons.append("insufficient aligned returns to assess portfolio Sharpe")
                incremental_sharpe = Decimal("0")
                incremental_cvar = Decimal("0")
                marginal_score = Decimal("0")
        else:
            current_sharpe = self._portfolio_sharpe(self.strategy_returns)
            projected_sharpe = self._portfolio_sharpe(projected_strategies)
            incremental_sharpe = projected_sharpe - current_sharpe

            current_cvar = self._portfolio_cvar(self.strategy_returns)
            projected_cvar = self._portfolio_cvar(projected_strategies)
            incremental_cvar = projected_cvar - current_cvar

            # Marginal score combines Sharpe boost and tail risk mitigation
            marginal_score = incremental_sharpe - (incremental_cvar * Decimal("0.5"))

            if (
                self.max_cvar_increase is not None
                and incremental_cvar > self.max_cvar_increase
            ):
                reasons.append(
                    f"marginal CVaR increase {incremental_cvar:.4f} exceeds limit {self.max_cvar_increase:.4f}"
                )

        return CorrelationCheckResult(
            is_accepted=not reasons,
            max_correlation_with_existing=max_correlation,
            correlated_strategies=correlated,
            incremental_sharpe=incremental_sharpe,
            rejection_reason="; ".join(reasons),
            incremental_cvar=incremental_cvar,
            marginal_score=marginal_score,
            archetype_share=archetype_share,
        )

    def get_portfolio_snapshot(self) -> PortfolioSnapshot:
        if not self.strategy_returns:
            return PortfolioSnapshot(
                0, Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")
            )

        correlations = [
            corr
            for idx, a in enumerate(self.strategy_returns.values())
            for b in list(self.strategy_returns.values())[idx + 1 :]
            if (corr := self._compute_correlation(a, b)) is not None
        ]
        portfolio_sharpe = self._portfolio_sharpe(self.strategy_returns)
        portfolio_cvar = self._portfolio_cvar(self.strategy_returns)
        avg_sharpe = sum(self.strategy_sharpe.values(), Decimal("0")) / Decimal(
            len(self.strategy_sharpe)
        )
        return PortfolioSnapshot(
            total_strategies=len(self.strategy_returns),
            portfolio_sharpe=portfolio_sharpe,
            mean_correlation=(
                sum(correlations, Decimal("0")) / Decimal(len(correlations))
                if correlations
                else Decimal("0")
            ),
            max_correlation=max(correlations, default=Decimal("0")),
            diversification_ratio=(
                portfolio_sharpe / avg_sharpe if avg_sharpe > 0 else Decimal("0")
            ),
            portfolio_cvar=portfolio_cvar,
        )

    def compute_risk_parity_weights(
        self,
        target_gross_leverage: Decimal = Decimal("1.0"),
    ) -> RiskParityWeightsResult:
        """Compute inverse-volatility risk-parity weights across active strategies."""
        if not self.strategy_returns:
            return RiskParityWeightsResult(
                weights={},
                volatilities={},
                risk_contributions={},
                portfolio_volatility=Decimal("0"),
            )

        volatilities: dict[str, Decimal] = {}
        for key, points in self.strategy_returns.items():
            vals = list(points.values())
            if len(vals) < 2:
                volatilities[key] = Decimal("0.01")
                continue
            n = Decimal(len(vals))
            mean = sum(vals, Decimal("0")) / n
            variance = sum(((v - mean) ** 2 for v in vals), Decimal("0")) / (n - 1)
            stdev = Decimal(str(math.sqrt(float(variance)))) if variance > 0 else Decimal("0.0001")
            ann_vol = stdev * Decimal(str(math.sqrt(self.periods_per_year)))
            volatilities[key] = max(ann_vol, Decimal("0.0001"))

        inv_vols = {k: Decimal("1.0") / vol for k, vol in volatilities.items()}
        total_inv = sum(inv_vols.values(), Decimal("0"))

        if total_inv <= Decimal("0"):
            eq_w = (target_gross_leverage / Decimal(len(self.strategy_returns))).quantize(
                Decimal("0.0001")
            )
            weights = {k: eq_w for k in self.strategy_returns}
        else:
            weights = {
                k: ((inv / total_inv) * target_gross_leverage).quantize(Decimal("0.0001"))
                for k, inv in inv_vols.items()
            }

        risk_contributions = {
            k: (weights[k] * volatilities[k]).quantize(Decimal("0.0001"))
            for k in weights
        }
        total_risk = sum(risk_contributions.values(), Decimal("0"))

        return RiskParityWeightsResult(
            weights=weights,
            volatilities=volatilities,
            risk_contributions=risk_contributions,
            portfolio_volatility=total_risk.quantize(Decimal("0.0001")),
        )

    def _cvar(
        self, returns: Sequence[Decimal], alpha: Decimal = Decimal("0.05")
    ) -> Decimal:
        """Calculate Conditional Value at Risk (Expected Shortfall) at tail percentile alpha (default 5%)."""
        if not returns:
            return Decimal("0")
        sorted_returns = sorted(returns)
        n = len(sorted_returns)
        tail_size = max(1, int(math.ceil(float(alpha) * n)))
        worst_returns = sorted_returns[:tail_size]
        mean_loss = -(sum(worst_returns, Decimal("0")) / Decimal(tail_size))
        return mean_loss

    def _portfolio_cvar(
        self,
        strategies: Mapping[str, Mapping[int, Decimal]],
        alpha: Decimal = Decimal("0.05"),
    ) -> Decimal:
        common = set.intersection(*(set(points) for points in strategies.values()))
        if len(common) < 2:
            return Decimal("0")
        count = Decimal(len(strategies))
        returns = [
            sum((points[t] for points in strategies.values()), Decimal("0")) / count
            for t in sorted(common)
        ]
        return self._cvar(returns, alpha=alpha)

    @staticmethod
    def _normalize_returns(
        returns: Mapping[int, Decimal] | Sequence[Decimal],
    ) -> dict[int, Decimal]:
        points = dict(returns) if isinstance(returns, Mapping) else dict(enumerate(returns))
        if any(
            not isinstance(value, Decimal) or not value.is_finite() for value in points.values()
        ):
            raise ValueError("returns must contain finite Decimal values")
        return points

    def _compute_correlation(
        self,
        returns_a: Mapping[int, Decimal] | Sequence[Decimal],
        returns_b: Mapping[int, Decimal] | Sequence[Decimal],
    ) -> Decimal | None:
        returns_a = self._normalize_returns(returns_a)
        returns_b = self._normalize_returns(returns_b)
        common = sorted(returns_a.keys() & returns_b.keys())
        if len(common) < self.min_trade_overlap:
            return None
        a = [returns_a[t] for t in common]
        b = [returns_b[t] for t in common]
        n = Decimal(len(common))
        mean_a = sum(a, Decimal("0")) / n
        mean_b = sum(b, Decimal("0")) / n
        centered_a = [value - mean_a for value in a]
        centered_b = [value - mean_b for value in b]
        var_a = sum((value**2 for value in centered_a), Decimal("0"))
        var_b = sum((value**2 for value in centered_b), Decimal("0"))
        if var_a == 0 or var_b == 0:
            return Decimal("0")
        covariance = sum((x * y for x, y in zip(centered_a, centered_b, strict=True)), Decimal("0"))
        return max(
            Decimal("-1"),
            min(Decimal("1"), covariance / Decimal(str(math.sqrt(float(var_a * var_b))))),
        )

    def _compute_correlation_padded(
        self,
        returns_a: Mapping[int, Decimal] | Sequence[Decimal],
        returns_b: Mapping[int, Decimal] | Sequence[Decimal],
    ) -> Decimal:
        """Compute correlation across union of returns, zero-padding periods where no trades occurred."""
        norm_a = self._normalize_returns(returns_a)
        norm_b = self._normalize_returns(returns_b)
        all_keys = sorted(norm_a.keys() | norm_b.keys())
        if len(all_keys) < 2:
            return Decimal("0")
        a = [norm_a.get(k, Decimal("0")) for k in all_keys]
        b = [norm_b.get(k, Decimal("0")) for k in all_keys]
        n = Decimal(len(all_keys))
        mean_a = sum(a, Decimal("0")) / n
        mean_b = sum(b, Decimal("0")) / n
        centered_a = [val - mean_a for val in a]
        centered_b = [val - mean_b for val in b]
        var_a = sum((val**2 for val in centered_a), Decimal("0"))
        var_b = sum((val**2 for val in centered_b), Decimal("0"))
        if var_a == 0 or var_b == 0:
            return Decimal("0")
        covariance = sum((x * y for x, y in zip(centered_a, centered_b, strict=True)), Decimal("0"))
        denom = Decimal(str(math.sqrt(float(var_a * var_b))))
        if denom == 0:
            return Decimal("0")
        return max(Decimal("-1"), min(Decimal("1"), covariance / denom))

    def _portfolio_sharpe(self, strategies: Mapping[str, Mapping[int, Decimal]]) -> Decimal:
        common = set.intersection(*(set(points) for points in strategies.values()))
        if len(common) < 2:
            return Decimal("0")
        count = Decimal(len(strategies))
        returns = [
            sum((points[t] for points in strategies.values()), Decimal("0")) / count
            for t in sorted(common)
        ]
        return self._sharpe(returns)

    def _sharpe(self, returns: Sequence[Decimal]) -> Decimal:
        if len(returns) < 2:
            return Decimal("0")
        n = Decimal(len(returns))
        mean = sum(returns, Decimal("0")) / n
        variance = sum(((value - mean) ** 2 for value in returns), Decimal("0")) / (n - 1)
        if variance <= 0:
            return Decimal("0")
        return Decimal(
            str((float(mean) / math.sqrt(float(variance))) * math.sqrt(self.periods_per_year))
        )
