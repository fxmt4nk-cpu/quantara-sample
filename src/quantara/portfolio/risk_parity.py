"""Phase 8 Multi-Asset Risk Parity and Volatility Targeting Engine.

Implements Equal Risk Contribution (ERC) and Hierarchical Risk Allocation
across disparate asset classes (Crypto, Forex, Metals) to guarantee that high-volatility
instruments (e.g. SOL, BTC) do not dominate portfolio variance, and cross-asset USD exposure
is budgeted systematically.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RiskParityAllocation:
    """Target risk parity weights and capital allocation."""

    weights: dict[str, Decimal]
    risk_contributions: dict[str, Decimal]
    volatility_scale: Decimal
    target_volatility_pct: Decimal
    realized_volatility_pct: Decimal


class MultiAssetRiskParityEngine:
    """Equal Risk Contribution (ERC) calculator across Crypto, Forex, and Metals."""

    DEFAULT_ASSET_CLASS_BUDGETS: dict[str, Decimal] = {
        "CRYPTO": Decimal("0.30"),  # BTC, ETH, SOL capped at 30% risk
        "FOREX": Decimal("0.45"),  # EUR, GBP, JPY allocated 45% risk
        "METALS": Decimal("0.25"),  # XAU allocated 25% risk
    }

    SYMBOL_CLASS_MAP: dict[str, str] = {
        "BTCUSD": "CRYPTO",
        "BTCUSDT": "CRYPTO",
        "ETHUSD": "CRYPTO",
        "ETHUSDT": "CRYPTO",
        "SOLUSD": "CRYPTO",
        "SOLUSDT": "CRYPTO",
        "EURUSD": "FOREX",
        "GBPUSD": "FOREX",
        "USDJPY": "FOREX",
        "XAUUSD": "METALS",
    }

    USD_FACTOR_LOADINGS: dict[str, Decimal] = {
        "EURUSD": Decimal("-1.0"),
        "GBPUSD": Decimal("-1.0"),
        "AUDUSD": Decimal("-1.0"),
        "NZDUSD": Decimal("-1.0"),
        "USDJPY": Decimal("1.0"),
        "USDCAD": Decimal("1.0"),
        "USDCHF": Decimal("1.0"),
        "XAUUSD": Decimal("-1.0"),
        "BTCUSD": Decimal("-1.0"),
        "BTCUSDT": Decimal("-1.0"),
        "ETHUSD": Decimal("-1.0"),
        "SOLUSD": Decimal("-1.0"),
    }

    def get_usd_factor_loading(self, symbol: str) -> Decimal:
        """Return directional exposure to USD for symbol (-1.0 if quote USD, +1.0 if base USD)."""
        clean = symbol.upper().replace("/", "").replace("-", "").replace("_", "")
        if clean in self.USD_FACTOR_LOADINGS:
            return self.USD_FACTOR_LOADINGS[clean]
        if clean.endswith("USD") or clean.endswith("USDT"):
            return Decimal("-1.0")
        if clean.startswith("USD"):
            return Decimal("1.0")
        return Decimal("0.0")

    def __init__(
        self,
        target_annual_vol_pct: Decimal = Decimal("15.0"),
        asset_class_budgets: Mapping[str, Decimal] | None = None,
    ) -> None:
        self.target_annual_vol_pct = target_annual_vol_pct
        self.asset_class_budgets = dict(asset_class_budgets or self.DEFAULT_ASSET_CLASS_BUDGETS)

    def calculate_inverse_vol_weights(
        self,
        volatilities: Mapping[str, Decimal],
    ) -> dict[str, Decimal]:
        """Compute naive inverse-volatility weights w_i = (1/sigma_i) / sum(1/sigma_j)."""
        valid_vols = {sym: vol for sym, vol in volatilities.items() if vol > Decimal("0.000001")}
        if not valid_vols:
            return {}

        inv_vols = {sym: Decimal("1.0") / vol for sym, vol in valid_vols.items()}
        total_inv = sum(inv_vols.values(), Decimal("0.0"))

        return {sym: (inv / total_inv).quantize(Decimal("0.0001")) for sym, inv in inv_vols.items()}

    def allocate_hierarchical_risk_parity(
        self,
        volatilities: Mapping[str, Decimal],
        account_balance: Decimal,
    ) -> RiskParityAllocation:
        """Compute hierarchical risk parity allocation clustered by asset class."""
        class_symbols: dict[str, list[str]] = {}
        for sym in volatilities:
            asset_class = self.SYMBOL_CLASS_MAP.get(sym.upper().replace("/", ""), "FOREX")
            class_symbols.setdefault(asset_class, []).append(sym)

        final_weights: dict[str, Decimal] = {}
        for asset_class, symbols in class_symbols.items():
            class_budget = self.asset_class_budgets.get(asset_class, Decimal("0.33"))
            sub_vols = {s: volatilities[s] for s in symbols if s in volatilities}
            sub_weights = self.calculate_inverse_vol_weights(sub_vols)
            for s, w in sub_weights.items():
                final_weights[s] = (w * class_budget).quantize(Decimal("0.0001"))

        total_w = sum(final_weights.values(), Decimal("0.0"))
        if total_w > Decimal("0"):
            final_weights = {
                s: (w / total_w).quantize(Decimal("0.0001")) for s, w in final_weights.items()
            }

        weighted_vol = sum(
            (final_weights[s] * volatilities[s] for s in final_weights),
            Decimal("0.0"),
        )

        vol_scale = Decimal("1.0")
        if weighted_vol > Decimal("0.0"):
            vol_scale = min(
                Decimal("1.0"),
                (self.target_annual_vol_pct / weighted_vol).quantize(Decimal("0.01")),
            )

        risk_contributions = {
            s: (final_weights[s] * volatilities[s]).quantize(Decimal("0.0001"))
            for s in final_weights
        }

        return RiskParityAllocation(
            weights=final_weights,
            risk_contributions=risk_contributions,
            volatility_scale=vol_scale,
            target_volatility_pct=self.target_annual_vol_pct,
            realized_volatility_pct=weighted_vol.quantize(Decimal("0.01")),
        )

    @staticmethod
    def calculate_moments(
        returns: Sequence[Decimal],
    ) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Compute (mean, std, skewness, excess_kurtosis) for a return series."""
        n = len(returns)
        if n < 4:
            return Decimal("0"), Decimal("0.01"), Decimal("0"), Decimal("0")
        mean = sum(returns, Decimal("0")) / Decimal(n)
        diffs = [r - mean for r in returns]
        var = sum((d**2 for d in diffs), Decimal("0")) / Decimal(n - 1)
        if var <= Decimal("0.0000000001"):
            return mean, Decimal("0.0001"), Decimal("0"), Decimal("0")
        std = Decimal(str(float(var) ** 0.5))
        skew = (sum((d**3 for d in diffs), Decimal("0")) / Decimal(n)) / (std**3)
        kurt = (sum((d**4 for d in diffs), Decimal("0")) / Decimal(n)) / (std**4) - Decimal("3.0")
        return mean, std, skew, kurt

    @classmethod
    def calculate_cornish_fisher_mvar(
        cls,
        returns: Sequence[Decimal],
        confidence: Decimal = Decimal("0.99"),
        timeframe_minutes: int = 15,
    ) -> Decimal:
        """Cornish-Fisher expansion Modified VaR (mVaR) capturing fat tails and negative skew.

        Adjusts the Gaussian quantile for higher moments to penalize tail risk:
        z_c = z + 1/6(z^2 - 1)S + 1/24(z^3 - 3z)K - 1/36(2z^3 - 5z)S^2
        """
        _mean, std, skew, kurt = cls.calculate_moments(returns)
        z = Decimal("2.3263") if confidence >= Decimal("0.98") else Decimal("1.6449")
        z2 = z**2
        z3 = z**3

        term_skew = (z2 - Decimal("1.0")) * skew / Decimal("6.0")
        term_kurt = (z3 - (Decimal("3.0") * z)) * kurt / Decimal("24.0")
        term_skew2 = ((Decimal("2.0") * z3) - (Decimal("5.0") * z)) * (skew**2) / Decimal("36.0")

        z_cf = z + term_skew + term_kurt - term_skew2
        z_cf = max(Decimal("1.0"), min(Decimal("10.0"), z_cf))

        bars_per_year = Decimal(str(362880 // max(1, timeframe_minutes)))
        ann_factor = Decimal(str(float(bars_per_year) ** 0.5))
        mvar_annual_pct = (std * z_cf * ann_factor * Decimal("100")).quantize(Decimal("0.01"))
        return max(Decimal("1.0"), mvar_annual_pct)

    def allocate_factor_risk_parity(
        self,
        volatilities: Mapping[str, Decimal],
        account_balance: Decimal,
        returns_series: Mapping[str, Sequence[Decimal]] | None = None,
        max_usd_factor_loading: Decimal = Decimal("0.35"),
    ) -> RiskParityAllocation:
        """Factor Risk Parity allocating risk across orthogonal factors (USD vs Idiosyncratic).

        Incorporates:
        1. Fat-tail Cornish-Fisher mVaR if returns_series is available.
        2. Neutralization of excessive USD collinear factor concentration.
        """
        effective_vols = dict(volatilities)
        if returns_series:
            for sym, rets in returns_series.items():
                if len(rets) >= 10:
                    effective_vols[sym] = self.calculate_cornish_fisher_mvar(rets)

        base_alloc = self.allocate_hierarchical_risk_parity(effective_vols, account_balance)
        weights = dict(base_alloc.weights)

        # Penalize assets with extreme fat-tail mVaR exceeding 2.5x target annual volatility
        tail_vol_cap = self.target_annual_vol_pct * Decimal("2.5")
        for s in list(weights.keys()):
            if s in effective_vols and effective_vols[s] > tail_vol_cap:
                tail_penalty = (tail_vol_cap / effective_vols[s]).quantize(Decimal("0.0001"))
                weights[s] = (weights[s] * tail_penalty).quantize(Decimal("0.0001"))

        pre_w = sum(weights.values(), Decimal("0.0"))
        if pre_w > Decimal("0"):
            weights = {s: (w / pre_w).quantize(Decimal("0.0001")) for s, w in weights.items()}

        usd_exposure = sum(
            (
                w * self.USD_FACTOR_LOADINGS.get(sym.upper().replace("/", ""), Decimal("0.0"))
                for sym, w in weights.items()
            ),
            Decimal("0.0"),
        )

        if usd_exposure < -max_usd_factor_loading and "USDJPY" in weights:
            delta = (-max_usd_factor_loading - usd_exposure) / Decimal("2.0")
            weights["USDJPY"] = (weights["USDJPY"] + delta).quantize(Decimal("0.0001"))
            neg_syms = [
                s
                for s in weights
                if s != "USDJPY"
                and self.USD_FACTOR_LOADINGS.get(s.upper().replace("/", ""), Decimal("0.0"))
                < Decimal("0")
            ]
            total_neg = sum((weights[s] for s in neg_syms), Decimal("0"))
            if total_neg > Decimal("0"):
                for s in neg_syms:
                    weights[s] = (weights[s] - (delta * (weights[s] / total_neg))).quantize(
                        Decimal("0.0001")
                    )
        elif usd_exposure > max_usd_factor_loading and "USDJPY" in weights:
            delta = (usd_exposure - max_usd_factor_loading) / Decimal("2.0")
            weights["USDJPY"] = max(Decimal("0.01"), weights["USDJPY"] - delta).quantize(
                Decimal("0.0001")
            )
            neg_syms = [
                s
                for s in weights
                if s != "USDJPY"
                and self.USD_FACTOR_LOADINGS.get(s.upper().replace("/", ""), Decimal("0.0"))
                < Decimal("0")
            ]
            total_neg = sum((weights[s] for s in neg_syms), Decimal("0"))
            if total_neg > Decimal("0"):
                for s in neg_syms:
                    weights[s] = (weights[s] + (delta * (weights[s] / total_neg))).quantize(
                        Decimal("0.0001")
                    )

        total_w = sum(weights.values(), Decimal("0.0"))
        if total_w > Decimal("0"):
            weights = {s: (w / total_w).quantize(Decimal("0.0001")) for s, w in weights.items()}

        weighted_vol = sum((weights[s] * effective_vols[s] for s in weights), Decimal("0.0"))
        vol_scale = Decimal("1.0")
        if weighted_vol > Decimal("0.0"):
            vol_scale = min(
                Decimal("1.0"),
                (self.target_annual_vol_pct / weighted_vol).quantize(Decimal("0.01")),
            )

        risk_contribs = {
            s: (weights[s] * effective_vols[s]).quantize(Decimal("0.0001")) for s in weights
        }

        return RiskParityAllocation(
            weights=weights,
            risk_contributions=risk_contribs,
            volatility_scale=vol_scale,
            target_volatility_pct=self.target_annual_vol_pct,
            realized_volatility_pct=weighted_vol.quantize(Decimal("0.01")),
        )

    def get_asset_class(self, symbol: str) -> str:
        """Return the asset class ('CRYPTO', 'FOREX', 'METALS') for symbol."""
        clean_sym = symbol.upper().replace("/", "").replace("-", "").replace("_", "")
        return self.SYMBOL_CLASS_MAP.get(clean_sym, "FOREX")

    def get_asset_class_budget(self, symbol: str) -> Decimal:
        """Return target risk budget ratio for the symbol's asset class."""
        asset_class = self.get_asset_class(symbol)
        return self.asset_class_budgets.get(asset_class, Decimal("0.33"))

    def estimate_annualized_vol(
        self,
        closes: Sequence[Decimal],
        timeframe_minutes: int = 15,
    ) -> Decimal:
        """Estimate annualized volatility percentage from close price series."""
        if len(closes) < 10:
            return Decimal("15.0")
        returns = [
            (closes[i] - closes[i - 1]) / closes[i - 1]
            for i in range(1, len(closes))
            if closes[i - 1] > Decimal("0")
        ]
        if len(returns) < 2:
            return Decimal("15.0")
        mean_ret = sum(returns, Decimal("0")) / Decimal(len(returns))
        var = sum((r - mean_ret) ** 2 for r in returns) / Decimal(len(returns) - 1)
        std = Decimal(str(float(var) ** 0.5))
        # Minutes per trading year ~ 252 * 24 * 60 = 362,880
        bars_per_year = Decimal(str(362880 // max(1, timeframe_minutes)))
        ann_factor = Decimal(str(float(bars_per_year) ** 0.5))
        vol = (std * ann_factor * Decimal("100")).quantize(Decimal("0.01"))
        return max(Decimal("1.0"), vol)

    def get_volatility_scale(
        self,
        symbol: str,
        realized_vol_pct: Decimal | None = None,
    ) -> Decimal:
        """Calculate volatility scale factor: min(1.0, target_vol / realized_vol)."""
        if realized_vol_pct is None or realized_vol_pct <= Decimal("0"):
            return Decimal("1.0")
        return min(
            Decimal("1.0"),
            (self.target_annual_vol_pct / realized_vol_pct).quantize(Decimal("0.01")),
        )

    def calculate_risk_scale(
        self,
        symbol: str,
        realized_vol_pct: Decimal | None = None,
    ) -> Decimal:
        """Calculate combined asset-class budget and volatility targeting multiplier."""
        budget = self.get_asset_class_budget(symbol)
        class_weight = budget / Decimal("0.3333")
        vol_scale = self.get_volatility_scale(symbol, realized_vol_pct)
        return (class_weight * vol_scale).quantize(Decimal("0.01"))

    def calculate_inventory_penalty(
        self,
        current_positions: Mapping[str, Decimal],
        candidate_symbol: str,
        candidate_side: str,
        candidate_notional: Decimal,
        total_equity: Decimal,
        lambda_param: Decimal = Decimal("2.0"),
        max_usd_skew_ratio: Decimal = Decimal("0.60"),
    ) -> tuple[Decimal, bool]:
        """Avellaneda-Stoikov inventory penalty on directional USD factor skew.

        Prevents cross-strategy risk stacking (e.g. concurrent Long EURUSD,
        Long GBPUSD, and Long XAUUSD which all heavily short USD).

        Returns:
            (multiplier, permitted):
                - multiplier: Decimal in [0.0, 1.0] to scale candidate position size.
                - permitted: bool indicating if trade is allowed under risk limits.
        """
        import math

        if total_equity <= Decimal("0"):
            return Decimal("0.0"), False

        # 1. Compute current net USD exposure across existing positions
        current_usd_exp = Decimal("0.0")
        for sym, notional in current_positions.items():
            loading = self.get_usd_factor_loading(sym)
            current_usd_exp += notional * loading

        # 2. Compute candidate USD impact
        cand_loading = self.get_usd_factor_loading(candidate_symbol)
        side_mult = Decimal("1.0") if candidate_side.upper() == "LONG" else Decimal("-1.0")
        cand_usd_delta = candidate_notional * side_mult * cand_loading

        post_usd_exp = current_usd_exp + cand_usd_delta
        post_skew_ratio = abs(post_usd_exp) / total_equity
        curr_skew_ratio = abs(current_usd_exp) / total_equity

        # 3. If trade reduces existing USD skew (hedging), permit full size
        if post_skew_ratio < curr_skew_ratio:
            return Decimal("1.0"), True

        # 4. If trade exceeds maximum USD skew threshold, block it
        if post_skew_ratio > max_usd_skew_ratio:
            return Decimal("0.0"), False

        # 5. Apply exponential Avellaneda-Stoikov inventory penalty: exp(-lambda * skew)
        penalty_float = math.exp(-float(lambda_param) * float(post_skew_ratio))
        mult = Decimal(str(round(penalty_float, 2)))
        mult = max(Decimal("0.10"), min(Decimal("1.0"), mult))

        return mult, True
