"""NVIDIA NIM Discovery Client Adapter (ADR-11, ADR-13, ADR-15).

Implements LLMClientProtocol using NVIDIA NIM (Nemotron 30B / Llama 3.2)
to autonomously formulate strategy specifications from hypothesis manifests.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from quantara.ai.nim_client import NimClient, NimModel
from quantara.discovery.context_provider import QuantaraContextProvider
from quantara.discovery.types import DiscoveryPromptManifest, LLMModelConfig

logger = logging.getLogger("quantara.discovery.nim_adapter")


class NimDiscoveryClient:
    """NVIDIA NIM client implementing LLMClientProtocol for autonomous strategy discovery."""

    def __init__(
        self,
        nim_client: NimClient | None = None,
        model: NimModel | str = NimModel.DEEP_REASONING,
    ) -> None:
        self.nim_client = nim_client or NimClient()
        self.model = model

    def generate(self, manifest: DiscoveryPromptManifest, config: LLMModelConfig) -> str:
        """Call NVIDIA NIM to synthesize a StrategySpec JSON satisfying the hypothesis manifest."""
        if not self.nim_client.is_configured():
            logger.info("NIM API key not set; falling back to deterministic hypothesis compiler.")
            return self._generate_fallback(manifest)

        target_inst = manifest.allowed_instruments[0] if manifest.allowed_instruments else "EUR/USD"
        target_tf = manifest.allowed_timeframes[0] if manifest.allowed_timeframes else "M15"
        clean_title = re.sub(r"[^a-zA-Z0-9_]", "_", manifest.hypothesis.title.lower())[:24]

        # Context7 Pattern: Dynamic documentation lookup & curated few-shot blueprint
        feature_docs = QuantaraContextProvider.get_feature_documentation(manifest.allowed_features)
        blueprint = QuantaraContextProvider.get_blueprint_for_theme(manifest.hypothesis.title)

        ref_blueprint = json.loads(json.dumps(blueprint))
        ref_spec = ref_blueprint["strategy_spec"]
        ref_spec["strategy_key"] = f"prometheus_{clean_title}"
        ref_spec["hypothesis_id"] = str(manifest.hypothesis.hypothesis_id)
        ref_spec["hypothesis_lineage_id"] = str(manifest.hypothesis.hypothesis_lineage_id)
        ref_spec["universe"]["instruments"] = [target_inst]
        ref_spec["universe"]["timeframes"] = [target_tf]
        ref_example_json = json.dumps(ref_blueprint, indent=2)

        system_prompt = (
            "You are FORGE/PROMETHEUS, Quantara's quantitative specification compiler. "
            "Translate market hypotheses into strictly compliant JSON StrategySpecs. "
            "You MUST begin your response immediately with '{' and output ONLY raw JSON. "
            "Zero conversational prose, zero thinking in response. "
            "Permitted condition operators: "
            "'cross_above', 'cross_below', 'gt', 'gte', 'lt', 'lte', 'eq', 'neq', 'then'. "
            "FORBIDDEN: Never use 'and' or 'or' as condition operators; place additional conditions in 'filters'. "
            "Never invent custom operators (e.g. 'is_outside_range' or 'between' are forbidden). "
            "Each condition MUST have 'op', 'a', 'b', 'lag' (integer >= 0). "
            "In 'inputs', 'feature' MUST be selected from Allowed Features (e.g. 'rsi@1.0.0'). "
            "Never declare raw price 'ohlcv' as a feature; OHLCV bars are built-in. "
            "Top-level key MUST be 'strategy_spec'. "
            "Output ONLY valid JSON."
        )

        user_prompt = (
            "Do NOT include conversational commentary, reasoning traces, or thinking text. "
            "Begin immediately with '{' and output strictly valid JSON.\n\n"
            f"Formulate a quantitative trading strategy for the following hypothesis:\n"
            f"Title: {manifest.hypothesis.title}\n"
            f"Rationale: {manifest.hypothesis.rationale}\n"
            f"Target Asset Classes: {', '.join(manifest.hypothesis.target_asset_classes)}\n"
            f"Allowed Instruments: {', '.join(manifest.allowed_instruments)}\n"
            f"Allowed Timeframes: {', '.join(manifest.allowed_timeframes)}\n\n"
            f"{feature_docs}\n\n"
            f"Instructions:\n"
            f"- Select indicators from the Feature Documentation that implement the hypothesis rationale.\n"
            f"- Every indicator used in conditions ('a' or 'b') or stops MUST be declared in 'inputs' with a unique 'id'.\n"
            f"- Respect Causality Rules: when comparing price against channel boundaries (e.g. Donchian), use lag >= 1.\n"
            f"- Universe: If entry condition only checks long breakout ('cross_above'), set 'allowed_sides': [\"long\"].\n"
            f"- Exit rules: Live engine only supports fixed brackets. Declare 'stop' with 'atr_multiple' and 'target_r' (e.g. '1.5', '2.0'). Never configure trailing stops.\n"
            f"- Parameter Search Space: MUST declare 2 to 3 tunable parameter ranges in 'search_space' (e.g. indicator periods, thresholds, stop ATR multiples) to allow Walk-Forward Optimization (WFO) to adapt across market regimes.\n\n"
            f"Output ONLY a valid JSON object matching this structural blueprint:\n"
            f"{ref_example_json}\n"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            response = self.nim_client.chat_completion_sync(
                messages=messages,
                model=self.model,
                max_tokens=1536,
                temperature=config.temperature if config.temperature > 0 else 0.1,
            )
            # Validate that response contains valid JSON structure
            cleaned = self._strip_fences(response)
            try:
                parsed = json.loads(cleaned)
            except Exception:
                cleaned = self._heal_json_syntax(cleaned)
                parsed = json.loads(cleaned)

            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                parsed = parsed[0]

            if isinstance(parsed, dict):
                for cand_key in (
                    "strategy_spec",
                    "strategy",
                    "spec",
                    "quantitative_strategy",
                    "trading_strategy",
                    "strategy_specification",
                ):
                    if cand_key in parsed and isinstance(parsed[cand_key], dict):
                        sub = parsed[cand_key]
                        ss = parsed.get("search_space", sub.get("search_space", {}))
                        rs = parsed.get("reasoning", sub.get("reasoning", ""))
                        return json.dumps(
                            {
                                "strategy_spec": sub,
                                "search_space": ss,
                                "reasoning": rs,
                            }
                        )

                # Check if root itself is the StrategySpec
                if any(k in parsed for k in ("universe", "entry", "inputs", "exit", "condition")):
                    return json.dumps(
                        {
                            "strategy_spec": parsed,
                            "search_space": parsed.get("search_space", {}),
                            "reasoning": parsed.get("reasoning", ""),
                        }
                    )

                # Check if any nested dict is the StrategySpec
                for v in parsed.values():
                    if isinstance(v, dict) and any(
                        sk in v for sk in ("universe", "entry", "inputs", "exit", "condition")
                    ):
                        ss = parsed.get("search_space", v.get("search_space", {}))
                        rs = parsed.get("reasoning", v.get("reasoning", ""))
                        return json.dumps(
                            {
                                "strategy_spec": v,
                                "search_space": ss,
                                "reasoning": rs,
                            }
                        )

            keys_repr = list(parsed.keys()) if isinstance(parsed, dict) else type(parsed).__name__
            logger.warning(
                "NIM response lacked 'strategy_spec'. Structure: %s. Snippet: %r. Using fallback.",
                keys_repr,
                response[:200],
            )
            return self._generate_fallback(manifest)
        except Exception as exc:
            snippet = response[:300] if "response" in locals() else "none"
            logger.warning(
                "NIM discovery call failed (%s). Snippet: %r. Using deterministic template.",
                exc,
                snippet,
            )
            return self._generate_fallback(manifest)

    @staticmethod
    def _heal_json_syntax(text: str) -> str:
        """Heal common LLM JSON syntax mistakes: comments, quotes, missing & trailing commas."""
        try:
            import json_repair

            repaired = json_repair.repair_json(text)
            if isinstance(repaired, str) and repaired:
                return repaired
        except Exception:
            pass

        cleaned = re.sub(r"//.*", "", text)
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
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return cleaned

    @staticmethod
    def _strip_fences(text: str) -> str:
        trimmed = text.strip()

        # 1. Search markdown code blocks first (reversed to prioritize final output block)
        fence_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", trimmed)
        blocks_to_search = list(reversed(fence_matches)) + [trimmed]

        decoder = json.JSONDecoder()
        for raw_block in blocks_to_search:
            clean_block = NimDiscoveryClient._heal_json_syntax(raw_block)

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
                            try:
                                import json_repair

                                repaired = json_repair.repair_json(sub)
                                if isinstance(repaired, str):
                                    obj = json.loads(repaired)
                                    if isinstance(obj, dict) and "strategy_spec" in obj:
                                        return json.dumps(obj)
                            except Exception:
                                pass

            # Also check if raw_block itself is a valid JSON object with strategy_spec
            try:
                obj = json.loads(clean_block)
                if isinstance(obj, dict) and "strategy_spec" in obj:
                    return json.dumps(obj)
            except Exception:
                pass

            # Search by brace decoding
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
                cand = NimDiscoveryClient._heal_json_syntax(
                    trimmed[start_brace : last_brace + 1].strip()
                )
                try:
                    obj = json.loads(cand)
                    if isinstance(obj, dict) and "strategy_spec" in obj:
                        return json.dumps(obj)
                except Exception:
                    try:
                        import json_repair

                        repaired = json_repair.repair_json(cand)
                        if isinstance(repaired, str):
                            obj = json.loads(repaired)
                            if isinstance(obj, dict) and "strategy_spec" in obj:
                                return json.dumps(obj)
                    except Exception:
                        return cand

        first_brace = trimmed.find("{")
        last_brace = trimmed.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cand = trimmed[first_brace : last_brace + 1].strip()
            if "strategy_spec" in cand:
                return cand
        return trimmed

    def _generate_fallback(self, manifest: DiscoveryPromptManifest) -> str:
        """Deterministic fallback producing a valid StrategySpec JSON."""
        inst = manifest.allowed_instruments[0] if manifest.allowed_instruments else "USD/JPY"
        tf = manifest.allowed_timeframes[0] if manifest.allowed_timeframes else "M5"
        hypo = manifest.hypothesis
        title_lower = hypo.title.lower()
        clean_hypo = re.sub(r"[^a-zA-Z0-9_]+", "_", hypo.title.lower()).strip("_")[:28]
        clean_key = f"prometheus_{clean_hypo}"

        if "break" in title_lower or "structure" in title_lower:
            payload: dict[str, Any] = {
                "strategy_spec": {
                    "schema_version": "strategy-spec/1",
                    "strategy_key": clean_key,
                    "hypothesis_id": str(hypo.hypothesis_id),
                    "hypothesis_lineage_id": str(hypo.hypothesis_lineage_id),
                    "universe": {
                        "instruments": [inst],
                        "timeframes": [tf],
                        "allowed_sides": ["long"],
                    },
                    "inputs": [
                        {
                            "id": "sb_val",
                            "feature": "sweep_break@1.0.0",
                            "series": "ohlcv",
                            "params": {
                                "int_len": "5",
                                "atr_period": "14",
                                "atr_min_mult": "0.7",
                                "body_pct": "0.5",
                                "close_pct": "0.3",
                                "max_risk_atr": "2.0",
                                "use_struct": "true",
                            },
                        },
                        {
                            "id": "mtf_val",
                            "feature": "mtf_bias@1.0.0",
                            "series": "close",
                            "params": {"fast_period": "20", "slow_period": "50", "multiplier": "4"},
                        },
                        {
                            "id": "atr_val",
                            "feature": "atr@1.0.0",
                            "series": "ohlcv",
                            "params": {"period": "14"},
                        },
                    ],
                    "entry": {
                        "condition": {"op": "eq", "a": "sb_val.long_signal", "b": "1", "lag": 0},
                        "filters": [
                            {"op": "eq", "a": "mtf_val", "b": "1", "lag": 0},
                        ],
                    },
                    "exit": {
                        "signal": {"op": "eq", "a": "sb_val.short_signal", "b": "1", "lag": 0},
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
                        "int_len": "5",
                        "atr_period": "14",
                        "atr_min_mult": "0.7",
                        "body_pct": "0.5",
                        "close_pct": "0.3",
                        "max_risk_atr": "2.0",
                        "stop_atr_k": "1.5",
                        "breakeven_at_r": "1.0",
                        "target_r": "2.0",
                        "time_stop_bars": 24,
                    },
                },
                "search_space": {
                    "int_len": [3, 5, 8],
                    "atr_period": [10, 14, 20],
                    "stop_atr_k": ["1.2", "1.5", "2.0"],
                    "breakeven_at_r": ["0.8", "1.0", "1.5"],
                },
                "reasoning": f"Liquidity sweep & breakout on {inst} with BOS/CHoCH filter.",
            }
            return json.dumps(payload, indent=2)

        if "fade" in title_lower or "arlf" in title_lower or "limit_fade" in title_lower:
            if "BTC" in inst or "ETH" in inst or "SOL" in inst:
                pip_size = "1.0"
                default_off1 = "800.0"
                default_off2 = "1300.0"
                default_sl = "450.0"
                search_off1 = ["600", "800", "1000"]
                search_off2 = ["1100", "1300", "1500"]
                search_sl = ["350", "450", "600"]
            elif "XAU" in inst:
                pip_size = "0.1"
                default_off1 = "50.0"
                default_off2 = "100.0"
                default_sl = "30.0"
                search_off1 = ["40", "50", "60"]
                search_off2 = ["90", "100", "110"]
                search_sl = ["20", "25", "30"]
            elif "JPY" in inst:
                pip_size = "0.01"
                default_off1 = "25.0"
                default_off2 = "50.0"
                default_sl = "20.0"
                search_off1 = ["20", "25", "30"]
                search_off2 = ["45", "50", "55"]
                search_sl = ["15", "20", "25"]
            else:
                pip_size = "0.0001"
                default_off1 = "25.0"
                default_off2 = "50.0"
                default_sl = "15.0"
                search_off1 = ["20", "25", "30"]
                search_off2 = ["45", "50", "55"]
                search_sl = ["15", "20", "25"]

            payload = {
                "strategy_spec": {
                    "schema_version": "strategy-spec/1",
                    "strategy_key": clean_key,
                    "hypothesis_id": str(hypo.hypothesis_id),
                    "hypothesis_lineage_id": str(hypo.hypothesis_lineage_id),
                    "universe": {
                        "instruments": [inst],
                        "timeframes": [tf],
                        "allowed_sides": ["long", "short"],
                    },
                    "inputs": [
                        {
                            "id": "arlf_val",
                            "feature": "asian_range_fade@1.0.0",
                            "series": "ohlcv",
                            "params": {
                                "pip_size": pip_size,
                                "off1": default_off1,
                                "off2": default_off2,
                                "sl_pips": default_sl,
                                "rr_mult": "2.0",
                                "session_start_hour": "0",
                                "session_end_hour": "8",
                                "expiry_hours": "12",
                                "max_trades_per_day": "2",
                            },
                        },
                        {
                            "id": "atr_val",
                            "feature": "atr@1.0.0",
                            "series": "ohlcv",
                            "params": {"period": "14"},
                        },
                    ],
                    "entry": {
                        "condition": {"op": "eq", "a": "arlf_val.long_signal", "b": "1", "lag": 0},
                        "filters": [],
                    },
                    "exit": {
                        "signal": {"op": "eq", "a": "arlf_val.short_signal", "b": "1", "lag": 0},
                        "stop": {
                            "type": "swing_extreme",
                            "lookback_bars": 8,
                            "buffer_ticks": 3,
                            "breakeven_at_r": "1.0",
                        },
                        "target_r": "2.0",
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
                        "off1": default_off1,
                        "off2": default_off2,
                        "rr_mult": "2.0",
                        "sl_pips": default_sl,
                        "pip_size": pip_size,
                    },
                },
                "search_space": {
                    "off1": search_off1,
                    "off2": search_off2,
                    "sl_pips": search_sl,
                    "rr_mult": ["1.5", "2.0", "2.5"],
                },
                "reasoning": (
                    f"Asian Range Limit Fade on {inst} fading post-Asia "
                    "liquidity extremes with 1:2 R:R."
                ),
            }
            return json.dumps(payload, indent=2)

        if "reversion" in title_lower or "exhaustion" in title_lower:
            payload = {
                "strategy_spec": {
                    "schema_version": "strategy-spec/1",
                    "strategy_key": clean_key,
                    "hypothesis_id": str(hypo.hypothesis_id),
                    "hypothesis_lineage_id": str(hypo.hypothesis_lineage_id),
                    "universe": {
                        "instruments": [inst],
                        "timeframes": [tf],
                        "allowed_sides": ["long"],
                    },
                    "inputs": [
                        {
                            "id": "mtf_bias_val",
                            "feature": "mtf_bias@1.0.0",
                            "series": "close",
                            "params": {"fast_period": "20", "slow_period": "50", "multiplier": "4"},
                        },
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
                        "condition": {"op": "cross_above", "a": "rsi_val", "b": "32", "lag": 0},
                        "filters": [],
                    },
                    "exit": {
                        "signal": {
                            "op": "cross_above",
                            "a": "close",
                            "b": "boll_val.middle",
                            "lag": 0,
                        },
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
                        "rsi_oversold": "28",
                        "bollinger_period": "20",
                        "stop_atr_k": "1.5",
                        "breakeven_at_r": "1.0",
                        "time_stop_bars": 48,
                    },
                },
                "search_space": {
                    "rsi_oversold": ["25", "28", "30"],
                    "stop_atr_k": ["1.2", "1.5", "2.0"],
                    "breakeven_at_r": ["0.8", "1.0", "1.2"],
                },
                "reasoning": f"Mean-reversion exhaustion on {inst} with 1.0R breakeven ratchet.",
            }
            return json.dumps(payload, indent=2)

        if "sweep" in title_lower or "london" in title_lower:
            payload = {
                "strategy_spec": {
                    "schema_version": "strategy-spec/1",
                    "strategy_key": clean_key,
                    "hypothesis_id": str(hypo.hypothesis_id),
                    "hypothesis_lineage_id": str(hypo.hypothesis_lineage_id),
                    "universe": {
                        "instruments": [inst],
                        "timeframes": [tf],
                        "allowed_sides": ["long"],
                    },
                    "inputs": [
                        {
                            "id": "fvg_val",
                            "feature": "fvg@1.0.0",
                            "series": "ohlcv",
                            "params": {"min_gap_pts": "0"},
                        },
                        {
                            "id": "sweep_val",
                            "feature": "liquidity_sweep@1.0.0",
                            "series": "ohlcv",
                            "params": {"lookback": "20", "hold_bars": "5"},
                        },
                        {
                            "id": "kz_val",
                            "feature": "kill_zone@1.0.0",
                            "series": "timestamps",
                            "params": {"session": "london"},
                        },
                        {
                            "id": "mtf_val",
                            "feature": "mtf_bias@1.0.0",
                            "series": "close",
                            "params": {
                                "fast_period": "10",
                                "slow_period": "30",
                                "multiplier": "12",
                            },
                        },
                        {
                            "id": "atr_val",
                            "feature": "atr@1.0.0",
                            "series": "ohlcv",
                            "params": {"period": "14"},
                        },
                    ],
                    "entry": {
                        "condition": {"op": "eq", "a": "sweep_val.sweep_low", "b": "1", "lag": 0},
                        "filters": [],
                    },
                    "exit": {
                        "signal": {"op": "eq", "a": "sweep_val.sweep_high", "b": "1", "lag": 0},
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
                        "sweep_lookback": "20",
                        "hold_bars": "5",
                        "atr_period": "14",
                        "stop_atr_k": "1.5",
                        "breakeven_at_r": "1.0",
                        "time_stop_bars": 36,
                    },
                },
                "search_space": {
                    "sweep_lookback": [15, 20, 25],
                    "hold_bars": [3, 5, 8],
                    "stop_atr_k": ["1.2", "1.5", "2.0"],
                    "breakeven_at_r": ["0.8", "1.0", "1.5"],
                },
                "reasoning": f"Liquidity sweep & FVG retest on {inst} during London open.",
            }
            return json.dumps(payload, indent=2)

        payload = {
            "strategy_spec": {
                "schema_version": "strategy-spec/1",
                "strategy_key": clean_key,
                "hypothesis_id": str(hypo.hypothesis_id),
                "hypothesis_lineage_id": str(hypo.hypothesis_lineage_id),
                "universe": {
                    "instruments": [inst],
                    "timeframes": [tf],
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
                        "id": "atr_val",
                        "feature": "atr@1.0.0",
                        "series": "ohlcv",
                        "params": {"period": "14"},
                    },
                ],
                "entry": {
                    "condition": {"op": "cross_above", "a": "fast_ema", "b": "slow_ema", "lag": 0},
                    "filters": [],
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
                    "atr_period": "14",
                    "stop_atr_k": "1.5",
                    "breakeven_at_r": "1.0",
                    "target_r": "2.0",
                    "time_stop_bars": 36,
                },
            },
            "search_space": {
                "fast_period": [8, 10, 12],
                "slow_period": [26, 30, 35],
                "stop_atr_k": ["1.2", "1.5", "2.0"],
            },
            "reasoning": f"Trend continuation on {inst} filtered by ATR bounds.",
        }
        return json.dumps(payload, indent=2)
