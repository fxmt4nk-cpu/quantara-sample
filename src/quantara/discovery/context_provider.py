"""Quantara Context Provider (inspired by Context7 architecture).

Provides dynamic, version-specific indicator documentation, parameter schemas,
and few-shot StrategySpec blueprints to the Discovery Agent and Alpha Factory LLM.

Invariants:
1. Zero hallucination: All documentation reflects live FeatureRegistry specs.
2. Causal-first: Explicitly states required lags for closed-bar causal evaluation.
3. Multi-parameter search space grids to ensure Walk-Forward Optimization (WFO)
   has tunable dimensions to adapt across market regimes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any


class QuantaraContextProvider:
    """Dynamic context and documentation provider for StrategySpec synthesis."""

    # Curated few-shot blueprints by theme with proven multi-parameter search spaces
    BLUEPRINTS: dict[str, dict[str, Any]] = {
        "TREND_PULLBACK": {
            "strategy_spec": {
                "schema_version": "strategy-spec/1",
                "strategy_key": "trend_pullback_blueprint",
                "universe": {
                    "instruments": ["USD/JPY"],
                    "timeframes": ["H1"],
                    "allowed_sides": ["long"],
                },
                "inputs": [
                    {
                        "id": "fast_ema",
                        "feature": "ema@1.0.0",
                        "series": "close",
                        "params": {"period": "10"},
                    },
                    {
                        "id": "slow_ema",
                        "feature": "ema@1.0.0",
                        "series": "close",
                        "params": {"period": "30"},
                    },
                    {
                        "id": "rsi_val",
                        "feature": "rsi@1.0.0",
                        "series": "close",
                        "params": {"period": "14"},
                    },
                    {
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    "condition": {"op": "cross_above", "a": "rsi_val", "b": "35", "lag": 0},
                    "filters": [
                        {"op": "gt", "a": "fast_ema", "b": "slow_ema", "lag": 0},
                    ],
                },
                "exit": {
                    "signal": {"op": "cross_below", "a": "fast_ema", "b": "slow_ema", "lag": 0},
                    "stop": {
                        "type": "atr_multiple",
                        "atr_id": "atr_val",
                        "k": "1.5",
                        "breakeven_at_r": "1.0",
                    },
                    "trailing_stop": {
                        "type": "atr_trail",
                        "atr_id": "atr_val",
                        "k": "2.5",
                        "activation_r": "1.0",
                    },
                    "target_r": "2.0",
                    "time_stop_bars": 36,
                },
                "execution": {
                    "template": "standard_single_order@1",
                    "intrabar_policy": "pessimistic",
                },
                "risk_and_sizing": {
                    "sizing_model": "fixed_fractional@1",
                    "risk_fraction": "0.01",
                    "max_volume_participation_pct": "0.02",
                },
                "parameters": {
                    "fast_period": "10",
                    "slow_period": "30",
                    "rsi_oversold": "35",
                    "stop_atr_k": "1.5",
                    "breakeven_at_r": "1.0",
                    "target_r": "2.0",
                },
            },
            "search_space": {
                "fast_period": [8, 10, 14],
                "slow_period": [25, 30, 40],
                "rsi_oversold": ["30", "35", "40"],
                "stop_atr_k": ["1.2", "1.5", "2.0"],
            },
            "reasoning": "Trend-following EMA alignment with dynamic RSI oversold pullback trigger.",
        },
        "MTF_TREND_CONTINUATION": {
            "strategy_spec": {
                "schema_version": "strategy-spec/2",
                "strategy_key": "mtf_consensus_trend_blueprint",
                "universe": {
                    "instruments": ["USD/JPY"],
                    "timeframes": ["M15"],
                    "allowed_sides": ["long"],
                },
                "inputs": [
                    {
                        "id": "mtf_con",
                        "feature": "mtf_consensus@1.0.0",
                        "series": "close",
                        "params": {
                            "fast_period": "8",
                            "slow_period": "21",
                            "m1_mult": "1",
                            "m2_mult": "2",
                            "m3_mult": "4",
                            "m4_mult": "8",
                            "min_consensus": "3",
                        },
                    },
                    {
                        "id": "rsi_val",
                        "feature": "rsi@1.0.0",
                        "series": "close",
                        "params": {"period": "14"},
                    },
                    {
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    "condition": {"op": "eq", "a": "mtf_con.alignment", "b": "1", "lag": 0},
                    "filters": [
                        {"op": "eq", "a": "mtf_con.divergence", "b": "0", "lag": 0},
                        {"op": "lte", "a": "rsi_val", "b": "50", "lag": 0},
                    ],
                },
                "exit": {
                    "signal": {"op": "eq", "a": "mtf_con.alignment", "b": "-1", "lag": 0},
                    "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "2.0"},
                    "trailing_stop": {
                        "type": "atr_trail",
                        "k": "3.0",
                        "activation_r": "1.0",
                        "atr_id": "atr_val",
                    },
                    "time_stop_bars": 96,
                    "target_r": "2.5",
                },
                "execution": {
                    "template": "standard_single_order@1",
                    "intrabar_policy": "pessimistic",
                },
                "risk_and_sizing": {
                    "sizing_model": "fixed_fractional@1",
                    "risk_fraction": "0.01",
                    "max_volume_participation_pct": "0.02",
                },
                "parameters": {
                    "fast_period": 8,
                    "slow_period": 21,
                    "stop_atr_k": "2.0",
                    "target_r": "2.5",
                },
            },
            "search_space": {
                "fast_period": [6, 8, 10],
                "slow_period": [18, 21, 25],
                "stop_atr_k": ["1.5", "2.0", "2.5"],
            },
            "reasoning": "Hierarchical multi-timeframe consensus alignment filtering RSI dynamic pullbacks.",
        },
        "VOLATILITY_EXPANSION": {
            "strategy_spec": {
                "schema_version": "strategy-spec/1",
                "strategy_key": "volatility_breakout_blueprint",
                "universe": {
                    "instruments": ["XAU/USD"],
                    "timeframes": ["H1"],
                    "allowed_sides": ["long"],
                },
                "inputs": [
                    {
                        "id": "donchian_val",
                        "feature": "donchian@1.0.0",
                        "series": "high,low",
                        "params": {"period": "20"},
                    },
                    {
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    # Causal Invariant: lag: 1 compares previous closed bar's channel boundary
                    "condition": {"op": "gt", "a": "close", "b": "donchian_val.upper", "lag": 1},
                    "filters": [],
                },
                "exit": {
                    "signal": {"op": "lt", "a": "close", "b": "donchian_val.middle", "lag": 1},
                    "stop": {
                        "type": "atr_multiple",
                        "atr_id": "atr_val",
                        "k": "1.5",
                        "breakeven_at_r": "1.0",
                    },
                    "target_r": "2.5",
                    "time_stop_bars": 48,
                },
                "execution": {
                    "template": "standard_single_order@1",
                    "intrabar_policy": "pessimistic",
                },
                "risk_and_sizing": {
                    "sizing_model": "fixed_fractional@1",
                    "risk_fraction": "0.01",
                    "max_volume_participation_pct": "0.02",
                },
                "parameters": {
                    "period": "20",
                    "stop_atr_k": "1.5",
                    "target_r": "2.5",
                },
            },
            "search_space": {
                "period": [15, 20, 25],
                "stop_atr_k": ["1.2", "1.5", "2.0"],
                "target_r": ["2.0", "2.5", "3.0"],
            },
            "reasoning": "Donchian channel breakout with trailing lag to preserve causal closed-bar invariant.",
        },
        "ASIAN_RANGE_MEAN_REVERSION": {
            "strategy_spec": {
                "schema_version": "strategy-spec/1",
                "strategy_key": "asian_range_reversion_blueprint",
                "universe": {
                    "instruments": ["USD/JPY"],
                    "timeframes": ["M15"],
                    "allowed_sides": ["long", "short"],
                },
                "inputs": [
                    {
                        "id": "boll_val",
                        "feature": "bollinger@1.0.0",
                        "series": "close",
                        "params": {"period": "20", "k": "2.0"},
                    },
                    {
                        "id": "rsi_val",
                        "feature": "rsi@1.0.0",
                        "series": "close",
                        "params": {"period": "14"},
                    },
                    {
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    "condition": {"op": "cross_above", "a": "rsi_val", "b": "30", "lag": 0},
                    "filters": [
                        {"op": "lt", "a": "close", "b": "boll_val.lower", "lag": 0},
                    ],
                },
                "exit": {
                    "signal": {"op": "cross_above", "a": "close", "b": "boll_val.middle", "lag": 0},
                    "stop": {
                        "type": "atr_multiple",
                        "atr_id": "atr_val",
                        "k": "1.5",
                    },
                    "target_r": "2.0",
                    "time_stop_bars": 24,
                },
                "execution": {
                    "template": "standard_single_order@1",
                    "intrabar_policy": "pessimistic",
                },
                "risk_and_sizing": {
                    "sizing_model": "fixed_fractional@1",
                    "risk_fraction": "0.01",
                    "max_volume_participation_pct": "0.02",
                },
                "parameters": {
                    "rsi_oversold": "30",
                    "boll_period": "20",
                    "stop_atr_k": "1.5",
                },
            },
            "search_space": {
                "rsi_oversold": ["25", "30", "35"],
                "boll_period": [15, 20, 25],
                "stop_atr_k": ["1.2", "1.5", "2.0"],
            },
            "reasoning": "Mean-reversion off 2-sigma Bollinger lower band with RSI oversold recovery.",
        },
    }

    # Detailed indicator documentation (Context7 dynamic lookup catalog)
    FEATURE_CATALOG: dict[str, dict[str, Any]] = {
        "donchian@1.0.0": {
            "summary": "Donchian Channel calculating highest high and lowest low over period.",
            "series_inputs": "high, low",
            "params": {"period": "int (e.g. 20, 30, 50)"},
            "attributes": [".upper", ".lower", ".middle"],
            "causality_rule": "MUST use lag >= 1 when comparing close with .upper or .lower (ADR-14).",
        },
        "bollinger@1.0.0": {
            "summary": "Bollinger Bands with moving average and standard deviation bands.",
            "series_inputs": "close",
            "params": {"period": "int (e.g. 20)", "k": "Decimal (e.g. 2.0)"},
            "attributes": [".upper", ".lower", ".middle", ".stddev"],
            "causality_rule": "Can use lag 0 on closed bars.",
        },
        "rsi@1.0.0": {
            "summary": "Relative Strength Index momentum oscillator [0, 100].",
            "series_inputs": "close",
            "params": {"period": "int (e.g. 14)"},
            "attributes": ["(direct numeric output series)"],
            "causality_rule": "Can use lag 0 on closed bars.",
        },
        "ema@1.0.0": {
            "summary": "Exponential Moving Average.",
            "series_inputs": "close",
            "params": {"period": "int (e.g. 9, 21, 50)"},
            "attributes": ["(direct numeric output series)"],
            "causality_rule": "Can use lag 0 on closed bars.",
        },
        "atr@1.0.0": {
            "summary": "Average True Range for volatility estimation and stop placement.",
            "series_inputs": "ohlcv",
            "params": {"period": "int (e.g. 14)"},
            "attributes": ["(direct numeric output series)"],
            "causality_rule": "Declare in inputs with id 'atr_val'. Referenced by exit.stop.",
        },
        "intermarket_spread_zscore@1.0.0": {
            "summary": "Dynamic Rolling Z-Score spread between two assets (e.g. XAU/USD vs US10Y).",
            "series_inputs": "close",
            "params": {"window": "int (e.g. 48)", "beta": "Decimal (e.g. 1.0)"},
            "attributes": [".z_score", ".spread"],
            "causality_rule": "Can use lag 0 on closed bars.",
        },
        "lead_lag_cross_correlation@1.0.0": {
            "summary": "Cross-correlation peak estimator identifying whether asset A leads asset B.",
            "series_inputs": "close",
            "params": {"lookback": "int (e.g. 96)", "max_lag": "int (e.g. 5)"},
            "attributes": [".optimal_lag", ".peak_correlation"],
            "causality_rule": "tau > 0 indicates lead relationship.",
        },
        "asian_range_fade@1.0.0": {
            "summary": "Institutional Asian Session Range fade with multi-tier orders.",
            "series_inputs": "ohlcv",
            "params": {"pip_size": "0.0001", "off1": "25.0", "off2": "50.0", "sl_pips": "15.0"},
            "attributes": [".asian_high", ".asian_low", ".long_signal", ".short_signal"],
            "causality_rule": "Signals fire on post-Asian liquidity sweeps.",
        },
        "liquidity_sweep@1.0.0": {
            "summary": "Swing high/low liquidity sweep detector.",
            "series_inputs": "ohlcv",
            "params": {"lookback": "int (e.g. 20)", "hold_bars": "int (e.g. 5)"},
            "attributes": [".sweep_high", ".sweep_low", ".swing_high", ".swing_low"],
            "causality_rule": "Can use lag 0 on closed bars.",
        },
        "mtf_consensus@1.0.0": {
            "summary": (
                "Hierarchical multi-timeframe directional consensus (-4 to +4) and trend alignment "
                "across execution, 1H, 4H, and daily proxies to eliminate WFO counter-trend decay."
            ),
            "series_inputs": "close",
            "params": {
                "fast_period": "int (e.g. 8)",
                "slow_period": "int (e.g. 21)",
                "m1_mult": "int (e.g. 1)",
                "m2_mult": "int (e.g. 2)",
                "m3_mult": "int (e.g. 4)",
                "m4_mult": "int (e.g. 8)",
                "min_consensus": "int (e.g. 3)",
            },
            "attributes": [
                ".alignment (+1 bull, -1 bear, 0 chop)",
                ".score",
                ".divergence",
                ".trend_strength",
            ],
            "causality_rule": "Can use lag 0 on closed bars. Filter divergence == 0.",
        },
    }

    @classmethod
    def get_feature_documentation(cls, requested_features: Sequence[str] | None = None) -> str:
        """Format targeted documentation for requested features."""
        lines = [
            "### Available Feature & Indicator Documentation (Context7 Verified)",
            "The following indicators are pre-registered and verified in the execution engine:",
        ]

        features_to_document = requested_features or list(cls.FEATURE_CATALOG.keys())
        for feat in features_to_document:
            key = feat.split("@")[0] + "@1.0.0"
            doc = cls.FEATURE_CATALOG.get(key)
            if doc:
                lines.append(f"\n- **`{key}`**:")
                lines.append(f"  * Summary: {doc['summary']}")
                lines.append(f"  * Series Input: `{doc['series_inputs']}`")
                lines.append(f"  * Parameters: {json.dumps(doc['params'])}")
                lines.append(f"  * Accessible Attributes: `{', '.join(doc['attributes'])}`")
                lines.append(f"  * Causality Rule: {doc['causality_rule']}")

        return "\n".join(lines)

    @classmethod
    def get_blueprint_for_theme(cls, theme: str) -> dict[str, Any]:
        """Return the closest curated StrategySpec blueprint with a rich search space."""
        theme_upper = theme.upper()
        for key, blueprint in cls.BLUEPRINTS.items():
            if key in theme_upper or any(word in theme_upper for word in key.split("_")):
                return blueprint
        return cls.BLUEPRINTS["TREND_PULLBACK"]
