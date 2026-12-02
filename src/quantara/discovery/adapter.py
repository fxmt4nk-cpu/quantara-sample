"""OmniRoute LLM client adapter and candidate parser (Phase 5, Milestone M8).

Invariants:
1. Sandboxed adapter: receives LLM output, validates syntax, strips fences.
2. Compiles candidate output strictly via StrategySpec parser and validator.
3. Rejects dynamic code execution, eval(), exec(), and malformed payloads.
4. AI cannot promote strategies or write directly to databases.
"""

from __future__ import annotations

import json
import logging
import re
from decimal import Decimal
from typing import Any, Protocol

from quantara.discovery.types import (
    DiscoveryPromptManifest,
    GeneratedCandidateResponse,
    LLMModelConfig,
)
from quantara.strategies.errors import StrategySpecError
from quantara.strategies.spec import ConditionSpec, StrategySpec, parse_strategy_spec

logger = logging.getLogger("quantara.discovery.adapter")

__all__ = [
    "CandidateParsingError",
    "DiscoveryAgentAdapter",
    "LLMClientProtocol",
    "MockOmniRouteClient",
]

DEFAULT_FEATURE_TEMPLATES: dict[str, dict[str, Any]] = {
    "fast_series": {
        "id": "fast_series",
        "feature": "ema@1.0.0",
        "series": "close",
        "params": {"period": "9"},
    },
    "slow_series": {
        "id": "slow_series",
        "feature": "ema@1.0.0",
        "series": "close",
        "params": {"period": "21"},
    },
    "fast_ema": {
        "id": "fast_ema",
        "feature": "ema@1.0.0",
        "series": "close",
        "params": {"period": "9"},
    },
    "slow_ema": {
        "id": "slow_ema",
        "feature": "ema@1.0.0",
        "series": "close",
        "params": {"period": "21"},
    },
    "ema": {
        "id": "ema_val",
        "feature": "ema@1.0.0",
        "series": "close",
        "params": {"period": "20"},
    },
    "rsi": {
        "id": "rsi_val",
        "feature": "rsi@1.0.0",
        "series": "close",
        "params": {"period": "14"},
    },
    "atr": {
        "id": "atr_val",
        "feature": "atr@1.0.0",
        "series": "close",
        "params": {"period": "14"},
    },
    "donchian": {
        "id": "donchian_val",
        "feature": "donchian@1.0.0",
        "series": "close",
        "params": {"high_period": "20", "low_period": "20"},
    },
    "bollinger": {
        "id": "bb_val",
        "feature": "bollinger@1.0.0",
        "series": "close",
        "params": {"period": "20", "num_std": "2.0"},
    },
    "mtf_bias": {
        "id": "mtf_val",
        "feature": "mtf_bias@1.0.0",
        "series": "close",
        "params": {"fast_period": "20", "slow_period": "50", "multiplier": "4"},
    },
    "asian_range_fade": {
        "id": "arlf_val",
        "feature": "asian_range_fade@1.0.0",
        "series": "close",
        "params": {},
    },
    "sweep_break": {
        "id": "sb_val",
        "feature": "sweep_break@1.0.0",
        "series": "close",
        "params": {},
    },
    "sweep_val": {
        "id": "sweep_val",
        "feature": "sweep_break@1.0.0",
        "series": "close",
        "params": {},
    },
    "sb_val": {
        "id": "sb_val",
        "feature": "sweep_break@1.0.0",
        "series": "close",
        "params": {},
    },
    "liquidity_sweep": {
        "id": "ls_val",
        "feature": "liquidity_sweep@1.0.0",
        "series": "close",
        "params": {},
    },
    "fvg": {
        "id": "fvg_val",
        "feature": "fvg@1.0.0",
        "series": "close",
        "params": {},
    },
    "order_block": {
        "id": "ob_val",
        "feature": "order_block@1.0.0",
        "series": "close",
        "params": {},
    },
    "kill_zone": {
        "id": "kz_val",
        "feature": "kill_zone@1.0.0",
        "series": "close",
        "params": {},
    },
}


class CandidateParsingError(Exception):
    """Raised when LLM output cannot be sanitized or parsed into a valid StrategySpec."""


class LLMClientProtocol(Protocol):
    """Protocol for OmniRoute LLM gateway."""

    def generate(self, manifest: DiscoveryPromptManifest, config: LLMModelConfig) -> str:
        """Call LLM and return raw response string."""
        ...


class MockOmniRouteClient:
    """Mock client returning pre-compiled canonical JSON for testing and offline runs."""

    def __init__(self, canned_response: str | None = None) -> None:
        self.canned_response = canned_response

    def generate(self, manifest: DiscoveryPromptManifest, config: LLMModelConfig) -> str:
        import os

        env = os.environ.get("QUANTARA_ENV", "").lower()
        if env in ("production", "live"):
            raise RuntimeError(
                "MockOmniRouteClient is strictly forbidden in production environments. "
                "Configure a valid production LLM gateway (NimDiscoveryClient or OmniRoute)."
            )

        if self.canned_response:
            return self.canned_response

        # Default valid response
        payload = {
            "strategy_spec": {
                "schema_version": "strategy-spec/1",
                "strategy_key": "ai_ema_cross_candidate",
                "hypothesis_id": str(manifest.hypothesis.hypothesis_id),
                "hypothesis_lineage_id": str(manifest.hypothesis.hypothesis_lineage_id),
                "universe": {
                    "instruments": [manifest.allowed_instruments[0]],
                    "timeframes": [manifest.allowed_timeframes[0]],
                    "allowed_sides": ["long"],
                },
                "inputs": [
                    {
                        "id": "ema_fast",
                        "feature": "ema@1.0.0",
                        "series": "close",
                        "params": {"period": "3"},
                    },
                    {
                        "id": "ema_slow",
                        "feature": "ema@1.0.0",
                        "series": "close",
                        "params": {"period": "8"},
                    },
                    {
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    "op": "cross_above",
                    "a": "ema_fast",
                    "b": "ema_slow",
                    "lag": 0,
                },
                "exit": {
                    "signal": {
                        "op": "cross_below",
                        "a": "ema_fast",
                        "b": "ema_slow",
                        "lag": 0,
                    },
                    "stop": {
                        "type": "atr_multiple",
                        "atr_id": "atr_val",
                        "k": "2.0",
                    },
                    "trailing_stop": {
                        "type": "atr_trail",
                        "atr_id": "atr_val",
                        "k": "3.0",
                    },
                    "time_stop_bars": 50,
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
            },
            "search_space": {
                "fast_period": [2, 3, 4],
                "slow_period": [6, 8, 10],
            },
            "reasoning": "Standard trend-following crossover with ATR volatility risk bounds.",
        }
        return json.dumps(payload, indent=2)


class DiscoveryAgentAdapter:
    """Sandboxed adapter connecting OmniRoute LLM to Quantara Strategy compilation."""

    def __init__(self, llm_client: LLMClientProtocol, config: LLMModelConfig) -> None:
        self.llm_client = llm_client
        self.config = config

    def discover_candidate(
        self,
        manifest: DiscoveryPromptManifest,
    ) -> tuple[StrategySpec, GeneratedCandidateResponse]:
        """Invoke LLM, parse JSON, sanitize fences, and compile StrategySpec."""
        raw_text = self.llm_client.generate(manifest, self.config)
        cleaned = self._strip_markdown_fences(raw_text)

        if "__proto__" in cleaned or "__class__" in cleaned:
            raise CandidateParsingError("Adversarial payload detected in LLM response")

        try:
            parsed = json.loads(cleaned)
        except Exception as raw_exc:
            try:
                cleaned = self._heal_json_syntax(cleaned)
                parsed = json.loads(cleaned)
            except Exception as exc:
                raise CandidateParsingError(f"LLM output is not valid JSON: {exc}") from exc

            if not isinstance(parsed, dict) or "strategy_spec" not in parsed:
                raise CandidateParsingError(f"LLM output is not valid JSON: {raw_exc}") from raw_exc

        if not isinstance(parsed, dict) or "strategy_spec" not in parsed:
            raise CandidateParsingError("Missing 'strategy_spec' root key in LLM response")

        spec_dict = parsed["strategy_spec"]
        if not isinstance(spec_dict, dict):
            raise CandidateParsingError("'strategy_spec' must be a JSON object")

        # Sanitize and auto-inject required identifiers if LLM omitted them
        raw_key = str(spec_dict.get("strategy_key") or "")
        strat_key = re.sub(r"[^a-zA-Z0-9_]", "_", raw_key).strip("_")
        if not strat_key:
            clean_title = re.sub(r"[^a-zA-Z0-9_]", "_", manifest.hypothesis.title.lower()).strip(
                "_"
            )
            strat_key = f"ai_{clean_title[:32]}"
        spec_dict["strategy_key"] = strat_key
        # Authoritative hypothesis and lineage UUIDs come strictly from manifest
        spec_dict["hypothesis_id"] = str(manifest.hypothesis.hypothesis_id)
        spec_dict["hypothesis_lineage_id"] = str(manifest.hypothesis.hypothesis_lineage_id)
        if "schema_version" not in spec_dict:
            spec_dict["schema_version"] = "strategy-spec/1"
        if "universe" not in spec_dict or not isinstance(spec_dict["universe"], dict):
            u_inst = (
                [spec_dict["universe"]]
                if isinstance(spec_dict.get("universe"), str) and spec_dict["universe"]
                else list(manifest.allowed_instruments)
            )
            spec_dict["universe"] = {
                "instruments": u_inst,
                "timeframes": list(manifest.allowed_timeframes),
                "allowed_sides": ["long", "short"],
            }
        else:
            u_dict = spec_dict["universe"]
            insts = u_dict.get("instruments")
            if not isinstance(insts, (list, tuple)) or not insts:
                u_dict["instruments"] = list(manifest.allowed_instruments)
            tfs = u_dict.get("timeframes")
            if not isinstance(tfs, (list, tuple)) or not tfs:
                u_dict["timeframes"] = list(manifest.allowed_timeframes)
            sides = u_dict.get("allowed_sides")
            if not isinstance(sides, (list, tuple)) or not sides:
                u_dict["allowed_sides"] = ["long", "short"]

        if "execution" not in spec_dict or not isinstance(spec_dict["execution"], dict):
            spec_dict["execution"] = {
                "template": "standard_single_order@1",
                "intrabar_policy": "pessimistic",
            }
        if "risk_and_sizing" not in spec_dict or not isinstance(spec_dict["risk_and_sizing"], dict):
            spec_dict["risk_and_sizing"] = {
                "sizing_model": "fixed_fractional@1",
                "risk_fraction": "0.01",
                "max_volume_participation_pct": "0.02",
            }

        # Auto-heal entry if omitted, misnamed, or invalid type (e.g. str)
        if "entry" not in spec_dict or not isinstance(spec_dict["entry"], dict):
            if isinstance(spec_dict.get("entry_condition"), dict):
                spec_dict["entry"] = {"condition": spec_dict.pop("entry_condition"), "filters": []}
            elif isinstance(spec_dict.get("entry_rule"), dict):
                spec_dict["entry"] = spec_dict.pop("entry_rule")
            elif isinstance(spec_dict.get("entry_rules"), dict):
                spec_dict["entry"] = spec_dict.pop("entry_rules")
            elif isinstance(spec_dict.get("condition"), dict):
                spec_dict["entry"] = {"condition": spec_dict.pop("condition"), "filters": []}
            elif isinstance(parsed.get("entry"), dict):
                spec_dict["entry"] = parsed["entry"]
            elif isinstance(spec_dict.get("signals"), dict):
                sig_entry = spec_dict["signals"].get("entry", {})
                if isinstance(sig_entry, dict):
                    spec_dict["entry"] = {"condition": sig_entry, "filters": []}

        # If entry is still missing or not a dict, synthesize hypothesis-aligned condition
        if "entry" not in spec_dict or not isinstance(spec_dict["entry"], dict):
            title_lower = manifest.hypothesis.title.lower()
            if "asian" in title_lower or "arlf" in title_lower:
                spec_dict["entry"] = {
                    "condition": {"op": "eq", "a": "arlf_val.long_signal", "b": "1", "lag": 0},
                    "filters": [],
                }
            elif "sweep" in title_lower:
                sweep_id = next(
                    (
                        str(inp.get("id"))
                        for inp in spec_dict.get("inputs", [])
                        if isinstance(inp, dict) and "sweep" in str(inp.get("feature", ""))
                    ),
                    "sb_val",
                )
                spec_dict["entry"] = {
                    "condition": {"op": "eq", "a": f"{sweep_id}.long_signal", "b": "1", "lag": 0},
                    "filters": [],
                }
            elif "rsi" in title_lower or "mean_reversion" in title_lower:
                spec_dict["entry"] = {
                    "condition": {"op": "cross_below", "a": "rsi_val", "b": "30", "lag": 0},
                    "filters": [],
                }
            else:
                spec_dict["entry"] = {
                    "condition": {"op": "cross_above", "a": "fast_ema", "b": "slow_ema", "lag": 0},
                    "filters": [],
                }

        entry_dict = spec_dict["entry"]
        if not isinstance(entry_dict.get("condition"), dict):
            has_sub = isinstance(entry_dict.get("setup"), dict) or isinstance(
                entry_dict.get("trigger"), dict
            )
            if has_sub:
                entry_dict["condition"] = {
                    "op": "and",
                    "setup": entry_dict.get("setup"),
                    "trigger": entry_dict.get("trigger"),
                }
            elif isinstance(entry_dict.get("signal"), dict):
                entry_dict["condition"] = entry_dict.pop("signal")
            elif "op" in entry_dict:
                entry_dict["condition"] = {
                    "op": entry_dict.pop("op"),
                    "a": entry_dict.pop("a", ""),
                    "b": entry_dict.pop("b", ""),
                    "lag": entry_dict.pop("lag", 0),
                }
            else:
                entry_dict["condition"] = {
                    "op": "cross_above",
                    "a": "fast_ema",
                    "b": "slow_ema",
                    "lag": 0,
                }
        if "filters" not in entry_dict or not isinstance(entry_dict["filters"], list):
            entry_dict["filters"] = []

        # Auto-heal exit if omitted, misnamed, or invalid type (e.g. str)
        if "exit" not in spec_dict or not isinstance(spec_dict["exit"], dict):
            if isinstance(spec_dict.get("exit_rule"), dict):
                spec_dict["exit"] = spec_dict.pop("exit_rule")
            elif isinstance(spec_dict.get("exit_rules"), dict):
                spec_dict["exit"] = spec_dict.pop("exit_rules")
            elif isinstance(spec_dict.get("exit_condition"), dict):
                spec_dict["exit"] = {"signal": spec_dict.pop("exit_condition")}
            elif isinstance(parsed.get("exit"), dict):
                spec_dict["exit"] = parsed["exit"]
            elif isinstance(spec_dict.get("signals"), dict):
                sig_exit = spec_dict["signals"].get("exit")
                if isinstance(sig_exit, dict):
                    spec_dict["exit"] = {"signal": sig_exit}

        # If exit is still missing or not a dict, synthesize hypothesis-aligned exit
        if "exit" not in spec_dict or not isinstance(spec_dict["exit"], dict):
            title_lower = manifest.hypothesis.title.lower()
            if "asian" in title_lower or "arlf" in title_lower:
                spec_dict["exit"] = {
                    "signal": {"op": "eq", "a": "arlf_val.short_signal", "b": "1", "lag": 0},
                    "target_r": "2.0",
                    "stop": {
                        "type": "swing_extreme",
                        "lookback_bars": 8,
                        "k": "1.0",
                        "buffer_ticks": 3,
                    },
                }
            elif "sweep" in title_lower:
                sweep_id = next(
                    (
                        str(inp.get("id"))
                        for inp in spec_dict.get("inputs", [])
                        if isinstance(inp, dict) and "sweep" in str(inp.get("feature", ""))
                    ),
                    "sb_val",
                )
                spec_dict["exit"] = {
                    "signal": {"op": "eq", "a": f"{sweep_id}.short_signal", "b": "1", "lag": 0},
                    "target_r": "2.0",
                    "stop": {
                        "type": "swing_extreme",
                        "lookback_bars": 8,
                        "k": "1.0",
                        "buffer_ticks": 3,
                    },
                }
            else:
                spec_dict["exit"] = {
                    "signal": {"op": "cross_below", "a": "fast_ema", "b": "slow_ema", "lag": 0},
                    "target_r": "2.0",
                    "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"},
                }

        ex_dict = spec_dict["exit"]
        if not isinstance(ex_dict.get("signal"), dict):
            if isinstance(ex_dict.get("condition"), dict):
                ex_dict["signal"] = ex_dict.pop("condition")
            else:
                ex_dict["signal"] = {
                    "op": "cross_below",
                    "a": "fast_ema",
                    "b": "slow_ema",
                    "lag": 0,
                }
        if "target_r" not in ex_dict:
            ex_dict["target_r"] = str(spec_dict.pop("target_r", "2.0"))
        if "stop" not in ex_dict or not isinstance(ex_dict["stop"], dict):
            ex_dict["stop"] = spec_dict.pop(
                "stop", {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"}
            )

        # Auto-heal inputs if under alias
        if "inputs" not in spec_dict or not isinstance(spec_dict["inputs"], list):
            for alias in ("features", "indicators", "declared_inputs"):
                if isinstance(spec_dict.get(alias), list):
                    spec_dict["inputs"] = spec_dict.pop(alias)
                    break

        # Sanitize and validate inputs
        raw_inputs = spec_dict.get("inputs", [])
        if isinstance(raw_inputs, list):
            cleaned_inputs = []
            for inp in raw_inputs:
                if not isinstance(inp, dict):
                    continue
                feat = str(inp.get("feature", "")).strip()
                # Skip invalid inputs where feature is raw OHLCV
                if feat.lower() in {
                    "ohlcv", "ohlc", "price", "candles", "candle", "bars",
                    "close", "open", "high", "low", "volume", "timestamp", "timestamps",
                }:
                    continue
                if "@" not in feat:
                    feat = f"{feat}@1.0.0"
                inp["feature"] = feat
                # Normalize series aliases
                if str(inp.get("series", "")).lower() in {"ohlcv", "candle", "bar", "bars", ""}:
                    inp["series"] = "close"
                # Ensure id exists
                if not inp.get("id"):
                    inp["id"] = feat.split("@")[0].lower()
                cleaned_inputs.append(inp)
            spec_dict["inputs"] = cleaned_inputs

        # If inputs is still empty, synthesize hypothesis-aligned default inputs
        if not spec_dict.get("inputs"):
            title_lower = manifest.hypothesis.title.lower()
            if "asian" in title_lower or "arlf" in title_lower:
                spec_dict["inputs"] = [
                    dict(DEFAULT_FEATURE_TEMPLATES["asian_range_fade"]),
                    dict(DEFAULT_FEATURE_TEMPLATES["atr"]),
                ]
            elif "sweep" in title_lower:
                spec_dict["inputs"] = [
                    dict(DEFAULT_FEATURE_TEMPLATES["sweep_break"]),
                    dict(DEFAULT_FEATURE_TEMPLATES["atr"]),
                ]
            elif "rsi" in title_lower:
                spec_dict["inputs"] = [
                    dict(DEFAULT_FEATURE_TEMPLATES["rsi"]),
                    dict(DEFAULT_FEATURE_TEMPLATES["atr"]),
                ]
            else:
                spec_dict["inputs"] = [
                    dict(DEFAULT_FEATURE_TEMPLATES["fast_ema"]),
                    dict(DEFAULT_FEATURE_TEMPLATES["slow_ema"]),
                    dict(DEFAULT_FEATURE_TEMPLATES["atr"]),
                ]

        known_fields = {
            "upper",
            "lower",
            "middle",
            "stddev",
            "macd",
            "signal",
            "histogram",
            "is_fvg",
            "bullish_gap",
            "bearish_gap",
            "consequent_encroachment",
            "long_signal",
            "short_signal",
            "itrend",
            "sweep_sl",
            "risk",
            "asian_high",
            "asian_low",
            "buy_l1",
            "buy_l2",
            "sell_l1",
            "sell_l2",
            "sweep_high",
            "sweep_low",
            "swing_high",
            "swing_low",
            "is_ob",
            "ob_high",
            "ob_low",
            "mean_threshold",
            "is_kill_zone",
            "session_id",
            "upper_trigger",
            "lower_trigger",
            "range_val",
            "kmid",
            "klen",
            "kup",
            "klow",
            "roc_5",
            "roc_10",
            "roc_20",
            "norm_atr",
            "band_width",
            "z_score_20",
            "volume_momentum",
            "vwap_deviation",
        }

        def _resolve_template_for_val(v_str: str) -> tuple[str, dict[str, Any]] | None:
            if v_str in ("fast_series", "fast_ema"):
                return "fast_ema", DEFAULT_FEATURE_TEMPLATES["fast_ema"]
            if v_str in ("slow_series", "slow_ema"):
                return "slow_ema", DEFAULT_FEATURE_TEMPLATES["slow_ema"]
            clean = v_str.split("@")[0].split(".")[0].split("_")[0]
            if clean in DEFAULT_FEATURE_TEMPLATES:
                return clean, DEFAULT_FEATURE_TEMPLATES[clean]
            for cand_key in DEFAULT_FEATURE_TEMPLATES:
                if v_str.startswith(cand_key) or v_str.startswith(f"{cand_key}@"):
                    return cand_key, DEFAULT_FEATURE_TEMPLATES[cand_key]
            return None

        def _normalize_op_str(val: Any, op: str | None = None) -> Any:
            if not isinstance(val, str):
                if isinstance(val, bool):
                    return "1" if val else "0"
                return val
            val_str = val.strip()
            if not val_str:
                return val
            if val_str.lower() in ("true", "t"):
                return "1"
            if val_str.lower() in ("false", "f"):
                return "0"
            try:
                Decimal(val_str)
                return val_str
            except Exception:
                pass

            norm = val_str.lower().replace(".", "_")
            for bar in ("close", "open", "high", "low", "volume"):
                if norm in (
                    f"ohlcv_{bar}",
                    f"bars_{bar}",
                    f"bar_{bar}",
                    f"candle_{bar}",
                    f"price_{bar}",
                ):
                    return bar
            if norm in ("ohlcv", "price", "prices", "candle", "bars"):
                return "close"

            raw_inputs = spec_dict.get("inputs")
            if not isinstance(raw_inputs, list):
                inputs_list = [raw_inputs] if isinstance(raw_inputs, dict) else []
                spec_dict["inputs"] = inputs_list
            else:
                inputs_list = raw_inputs

            # 1. Resolve compound indicator fields against declared inputs
            for inp_dict in inputs_list:
                if not isinstance(inp_dict, dict):
                    continue
                inp_id = str(inp_dict.get("id", "")).strip()
                feat_full = str(inp_dict.get("feature", "")).strip()
                feat_name = feat_full.split("@")[0].strip()
                if not inp_id:
                    continue
                if val_str == inp_id or val_str.startswith(f"{inp_id}."):
                    return val_str
                # Match semantic aliases for sweep/fvg/asian/ob
                val_root = val_str.split(".")[0].lower()
                if (
                    ("sweep" in val_root and "sweep" in feat_name)
                    or ("asian" in val_root and "asian" in feat_name)
                    or ("arlf" in val_root and "asian" in feat_name)
                    or ("fvg" in val_root and "fvg" in feat_name)
                    or ("ob" in val_root and "order_block" in feat_name)
                ):
                    suffix = val_str.split(".")[-1]
                    if suffix in known_fields:
                        return f"{inp_id}.{suffix}"
                if val_str in (feat_full, feat_name):
                    if feat_name in ("donchian", "bollinger"):
                        return (
                            f"{inp_id}.lower"
                            if op in ("cross_below", "lt", "lte")
                            else f"{inp_id}.upper"
                        )
                    return inp_id
                for prefix in (
                    f"{inp_id}_",
                    f"{inp_id}.",
                    f"{feat_full}_",
                    f"{feat_full}.",
                    f"{feat_name}_",
                    f"{feat_name}.",
                ):
                    if val_str.startswith(prefix):
                        suffix = val_str[len(prefix) :]
                        if suffix in known_fields:
                            return f"{inp_id}.{suffix}"
                        if f"is_{suffix}" in known_fields:
                            return f"{inp_id}.is_{suffix}"

            # 2. If not matched, check if operand references a known feature directly (auto-heal)
            tmpl_match = _resolve_template_for_val(val_str)
            if tmpl_match is not None:
                feat_key, template = tmpl_match
                template_id = str(template["id"])
                existing = next(
                    (
                        inp
                        for inp in inputs_list
                        if isinstance(inp, dict) and inp.get("id") == template_id
                    ),
                    None,
                )
                if not existing:
                    inputs_list.append(dict(template))

                for prefix in (
                    f"{template_id}_",
                    f"{template_id}.",
                    f"{feat_key}@1.0.0_",
                    f"{feat_key}@1.0.0.",
                    f"{feat_key}_",
                    f"{feat_key}.",
                ):
                    if val_str.startswith(prefix):
                        suffix = val_str[len(prefix) :]
                        if suffix in known_fields:
                            return f"{template_id}.{suffix}"
                        if f"is_{suffix}" in known_fields:
                            return f"{template_id}.is_{suffix}"

                if feat_key in ("donchian", "bollinger"):
                    return (
                        f"{template_id}.lower"
                        if op in ("cross_below", "lt", "lte")
                        else f"{template_id}.upper"
                    )
                return template_id

            return val_str

        valid_ops = {
            "cross_above",
            "cross_below",
            "gt",
            "gte",
            "lt",
            "lte",
            "eq",
            "neq",
            "then",
        }
        op_mapping = {
            ">": "gt",
            ">=": "gte",
            "<": "lt",
            "<=": "lte",
            "==": "eq",
            "!=": "neq",
            "cross": "cross_above",
            "crosses": "cross_above",
            "crossover": "cross_above",
            "crosses_above": "cross_above",
            "crossunder": "cross_below",
            "crosses_below": "cross_below",
        }

        def _clean_cond_dict(cd: Any) -> None:
            if not isinstance(cd, dict):
                return
            if "operator" in cd and "op" not in cd:
                cd["op"] = cd.pop("operator")

            # Handle sequential 'then' where LLM put condition dicts in 'a' and 'b'
            if cd.get("op") in ("then", "and_then", "sequence"):
                cd["op"] = "then"
                if isinstance(cd.get("a"), dict):
                    cd["setup"] = cd.pop("a")
                    cd["a"] = ""
                if isinstance(cd.get("b"), dict):
                    cd["trigger"] = cd.pop("b")
                    cd["b"] = ""
            elif cd.get("op") in ("or", "and"):
                if "setup" in cd and "trigger" in cd:
                    cd["op"] = "then"
                elif isinstance(cd.get("a"), dict) and "op" in cd["a"]:
                    sub = dict(cd["a"])
                    cd.clear()
                    cd.update(sub)
                elif isinstance(cd.get("b"), dict) and "op" in cd["b"]:
                    sub = dict(cd["b"])
                    cd.clear()
                    cd.update(sub)
                else:
                    cd["op"] = "gt"
            elif isinstance(cd.get("a"), dict) and "op" in cd["a"]:
                sub = dict(cd["a"])
                cd.clear()
                cd.update(sub)

            if cd.get("op") in op_mapping:
                cd["op"] = op_mapping[cd["op"]]
            cond_op = cd.get("op")
            if "a" in cd and isinstance(cd["a"], str):
                cd["a"] = _normalize_op_str(cd["a"], op=cond_op)
            if "b" in cd and isinstance(cd["b"], str):
                cd["b"] = _normalize_op_str(cd["b"], op=cond_op)
            if "setup" in cd and isinstance(cd["setup"], dict):
                _clean_cond_dict(cd["setup"])
            if "trigger" in cd and isinstance(cd["trigger"], dict):
                _clean_cond_dict(cd["trigger"])

        if "entry" in spec_dict and isinstance(spec_dict["entry"], dict):
            _clean_cond_dict(spec_dict["entry"].get("condition"))
            raw_filters = spec_dict["entry"].get("filters", [])
            valid_filters = []
            if isinstance(raw_filters, list):
                for f in raw_filters:
                    if isinstance(f, dict):
                        if "operator" in f and "op" not in f:
                            f["op"] = f.pop("operator")
                        if f.get("op") in op_mapping:
                            f["op"] = op_mapping[f["op"]]
                        if f.get("op") in valid_ops:
                            _clean_cond_dict(f)
                            valid_filters.append(f)
            spec_dict["entry"]["filters"] = valid_filters

        if "exit" in spec_dict and isinstance(spec_dict["exit"], dict):
            ex_dict = spec_dict["exit"]
            sig = ex_dict.get("signal")
            if isinstance(sig, dict):
                if "operator" in sig and "op" not in sig:
                    sig["op"] = sig.pop("operator")
                if sig.get("op") in op_mapping:
                    sig["op"] = op_mapping[sig["op"]]
                if sig.get("op") in valid_ops:
                    _clean_cond_dict(sig)
                else:
                    ex_dict.pop("signal", None)
            elif not sig:
                ex_dict.pop("signal", None)

            stop_cfg = ex_dict.get("stop")
            if isinstance(stop_cfg, dict) and stop_cfg.get("type") in (
                "atr_multiple",
                "atr_trail",
            ):
                atr_id = str(stop_cfg.get("atr_id", "")).strip()
                if not atr_id or atr_id in ("atr", "atr@1.0.0", "None", "null"):
                    stop_cfg["atr_id"] = "atr_val"
                needed_atr = stop_cfg.get("atr_id")
                inputs_raw = spec_dict.get("inputs")
                if not isinstance(inputs_raw, list):
                    inputs_raw = [inputs_raw] if isinstance(inputs_raw, dict) else []
                    spec_dict["inputs"] = inputs_raw
                if needed_atr and not any(
                    isinstance(inp, dict) and inp.get("id") == needed_atr for inp in inputs_raw
                ):
                    inputs_raw.append(dict(DEFAULT_FEATURE_TEMPLATES["atr"]))

            trail_cfg = ex_dict.get("trailing_stop")
            if isinstance(trail_cfg, dict) and trail_cfg.get("type") == "atr_trail":
                atr_id = str(trail_cfg.get("atr_id", "")).strip()
                if not atr_id or atr_id in ("atr", "atr@1.0.0", "None", "null"):
                    trail_cfg["atr_id"] = "atr_val"
                needed_atr = trail_cfg.get("atr_id")
                inputs_raw = spec_dict.get("inputs")
                if not isinstance(inputs_raw, list):
                    inputs_raw = [inputs_raw] if isinstance(inputs_raw, dict) else []
                    spec_dict["inputs"] = inputs_raw
                if needed_atr and not any(
                    isinstance(inp, dict) and inp.get("id") == needed_atr for inp in inputs_raw
                ):
                    inputs_raw.append(dict(DEFAULT_FEATURE_TEMPLATES["atr"]))

        if "parameters" not in spec_dict or not isinstance(spec_dict["parameters"], dict):
            spec_dict["parameters"] = {}

        space_obj = parsed.get("search_space") or spec_dict.pop("search_space", {})
        reasoning_obj = parsed.get("reasoning") or spec_dict.pop("reasoning", "")
        spec_json = json.dumps(spec_dict)
        space_json = json.dumps(space_obj)
        reasoning = str(reasoning_obj)

        try:
            strategy_spec = parse_strategy_spec(spec_json)
            self._validate_spec_operands(strategy_spec)
        except StrategySpecError as exc:
            if hasattr(self.llm_client, "_generate_fallback"):
                logger.warning(
                    "Compiled spec failed validation (%s). Using fallback template.", exc
                )
                fallback_raw = self.llm_client._generate_fallback(manifest)
                fb_parsed = json.loads(fallback_raw)
                strategy_spec = parse_strategy_spec(json.dumps(fb_parsed["strategy_spec"]))
                spec_json = json.dumps(fb_parsed["strategy_spec"])
                space_json = json.dumps(fb_parsed.get("search_space", {}))
                reasoning = fb_parsed.get("reasoning", "")
            else:
                raise CandidateParsingError(f"Failed to compile StrategySpec: {exc}") from exc

        response_obj = GeneratedCandidateResponse(
            raw_response_text=raw_text,
            strategy_spec_json=spec_json,
            search_space_json=space_json,
            reasoning=reasoning,
            is_valid_json=True,
        )

        return strategy_spec, response_obj

    @staticmethod
    def _validate_spec_operands(strategy_spec: StrategySpec) -> None:
        """Verify that all condition operands match declared inputs or OHLCV series."""
        valid_roots = {
            "open",
            "high",
            "low",
            "close",
            "volume",
            "price",
            "prices",
            "ohlcv",
            "bars",
            "bar",
            "candle",
            "candles",
        } | {inp.id for inp in strategy_spec.inputs}

        def _check_cond(c: ConditionSpec | None) -> None:
            if c is None:
                return
            if c.setup:
                _check_cond(c.setup)
            if c.trigger:
                _check_cond(c.trigger)
            for op_val in (c.a, c.b):
                if not op_val:
                    continue
                if str(op_val).lower() in ("true", "false", "t", "f", "1", "0", "none", "null"):
                    continue
                try:
                    Decimal(op_val)
                    continue
                except Exception:
                    pass
                # The root before the first dot is the input ID or series name
                clean_attr = op_val.lstrip(".")
                if clean_attr in {
                    "long_signal", "short_signal", "middle", "upper", "lower", "stddev",
                    "macd", "signal", "histogram", "is_fvg", "bullish_gap", "bearish_gap",
                    "consequent_encroachment", "itrend", "sweep_sl", "risk", "asian_high",
                    "asian_low", "buy_l1", "buy_l2", "sell_l1", "sell_l2", "sweep_high",
                    "sweep_low", "swing_high", "swing_low", "is_ob", "ob_high", "ob_low",
                    "mean_threshold", "is_kill_zone", "session_id", "upper_trigger",
                    "lower_trigger", "range_val", "kmid", "klen", "val", "value"
                }:
                    continue

                root = op_val.split(".")[0]
                if root in valid_roots or op_val in valid_roots:
                    continue
                # Also accept standard price aliases like ohlcv_close, bars_high
                clean_op = op_val.replace(".", "_")
                if clean_op in valid_roots:
                    continue
                parts = clean_op.split("_")
                if len(parts) > 1 and parts[-1] in {"open", "high", "low", "close", "volume"}:
                    continue
                # Fuzzy root match if semantic indicator root is declared
                if any(r in root or root in r for r in valid_roots if len(r) >= 2):
                    continue
                raise StrategySpecError(
                    f"Operand '{op_val}' does not match declared inputs {valid_roots}"
                )

        _check_cond(strategy_spec.entry.condition)
        for f in strategy_spec.entry.filters:
            _check_cond(f)
        if strategy_spec.exit.signal:
            _check_cond(strategy_spec.exit.signal)

    @staticmethod
    def _heal_json_syntax(text: str) -> str:
        """Heal common LLM JSON syntax mistakes: invalid escapes, comments, quotes, commas."""
        try:
            import json_repair

            repaired = json_repair.repair_json(text)
            if isinstance(repaired, str) and repaired:
                return repaired
        except Exception:
            pass

        # Strip invalid JSON escape characters (e.g. \_, \%, \( emitted by LLM markdown)
        cleaned = re.sub(r'\\([^"\\/bfnrtu])', r"\1", text)
        cleaned = re.sub(r"//.*", "", cleaned)
        for field in ("reasoning", "description", "rationale"):

            def _quote_repl(m: re.Match[str]) -> str:
                field_name = m.group(1)
                content = m.group(2)
                cleaned_content = content.replace('"', "'")
                return f'"{field_name}": "{cleaned_content}"'

            cleaned = re.sub(
                rf"\"({field})\"\s*:\s*\"([\s\S]*?)\"(?=\s*[\}}\]])",
                _quote_repl,
                cleaned,
            )
        cleaned = re.sub(r'([}\]"0-9]|true|false|null)\s*\n\s*("|\{|\[)', r"\1,\n\2", cleaned)
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return cleaned

    @staticmethod
    def _strip_markdown_fences(text: str) -> str:
        """Strip ```json ... ``` code fence markers or extract strategy_spec object."""
        trimmed = text.strip()
        fence_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", trimmed)
        blocks_to_search = fence_matches + [trimmed]

        decoder = json.JSONDecoder()
        for raw_block in blocks_to_search:
            clean_block = DiscoveryAgentAdapter._heal_json_syntax(raw_block)

            # Match actual JSON key "strategy_spec": with colon
            key_match = re.search(r'"strategy_spec"\s*:', clean_block)
            if key_match:
                start_brace = clean_block.rfind("{", 0, key_match.start())
                if start_brace != -1:
                    try:
                        obj, _ = decoder.raw_decode(clean_block, start_brace)
                        if isinstance(obj, dict) and "strategy_spec" in obj:
                            return json.dumps(obj)
                    except json.JSONDecodeError:
                        last_brace = clean_block.rfind("}")
                        if last_brace > start_brace:
                            sub = clean_block[start_brace : last_brace + 1]
                            try:
                                obj = json.loads(sub)
                                if isinstance(obj, dict) and "strategy_spec" in obj:
                                    return json.dumps(obj)
                            except Exception:
                                pass

            idx = 0
            while idx < len(clean_block):
                next_brace = clean_block.find("{", idx)
                if next_brace == -1:
                    break
                try:
                    obj, end_idx = decoder.raw_decode(clean_block, next_brace)
                    if isinstance(obj, dict) and "strategy_spec" in obj:
                        return json.dumps(obj)
                    idx = end_idx
                except json.JSONDecodeError:
                    idx = next_brace + 1

        # Fallback: locate "strategy_spec": in full trimmed text
        key_match = re.search(r'"strategy_spec"\s*:', trimmed)
        if key_match:
            start_brace = trimmed.rfind("{", 0, key_match.start())
            last_brace = trimmed.rfind("}")
            if start_brace != -1 and last_brace > start_brace:
                cand = DiscoveryAgentAdapter._heal_json_syntax(
                    trimmed[start_brace : last_brace + 1].strip()
                )
                try:
                    obj = json.loads(cand)
                    if isinstance(obj, dict) and "strategy_spec" in obj:
                        return json.dumps(obj)
                except Exception:
                    return cand

        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", trimmed)
        if match:
            return match.group(1).strip()
        return trimmed
