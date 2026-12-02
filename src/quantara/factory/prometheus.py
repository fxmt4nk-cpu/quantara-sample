"""PROMETHEUS Autonomous Hypothesis Engine (ADR-10, ADR-11, ADR-13, ADR-32).

Uses NVIDIA NIM (Nemotron 30B / Llama 3.2) and Combinator economic rules to
continuously formulate economically grounded strategy hypotheses and compile
them into canonical StrategySpecs.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from uuid import UUID, uuid4

from quantara.ai.nim_client import NimClient, NimModel
from quantara.control.discord_transport import DiscordTransport, get_discord_transport
from quantara.discovery.adapter import DiscoveryAgentAdapter
from quantara.discovery.nim_adapter import NimDiscoveryClient
from quantara.discovery.types import (
    DiscoveryPromptManifest,
    GeneratedCandidateResponse,
    HypothesisRegistration,
    LLMModelConfig,
)
from quantara.factory.ontology import ConceptRegistry, get_default_ontology_registry
from quantara.strategies.spec import StrategySpec
from quantara.strategies.templates import build_mtf_consensus_spec

logger = logging.getLogger("quantara.factory.prometheus")

EXCLUDED_SYMBOLS: frozenset[str] = frozenset({"SOL/USD", "SOLUSDT", "SOL/USDT", "SOLUSD", "SOL"})

ALLOWED_ROTATION_INSTRUMENTS: tuple[str, ...] = (
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "AUD/USD",
    "USD/CAD",
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
)

ALLOWED_ROTATION_TIMEFRAMES: tuple[str, ...] = ("M5", "M15", "H1")


def _validate_symbol_allowed(symbol: str) -> None:
    """Validate that symbol is permitted in Alpha Factory (SOL/USD strictly excluded)."""
    norm = symbol.upper().replace("/", "").replace("-", "").replace("_", "")
    if norm in {"SOLUSD", "SOLUSDT", "SOL"}:
        raise ValueError(
            f"Symbol '{symbol}' is strictly excluded from Alpha Factory discovery universe."
        )


def get_rotation_parameters(cycle_index: int) -> tuple[str, str, float]:
    """Deterministically rotate instrument, timeframe, and temperature per cycle."""
    inst = ALLOWED_ROTATION_INSTRUMENTS[cycle_index % len(ALLOWED_ROTATION_INSTRUMENTS)]
    tf = ALLOWED_ROTATION_TIMEFRAMES[(cycle_index // len(ALLOWED_ROTATION_INSTRUMENTS)) % len(ALLOWED_ROTATION_TIMEFRAMES)]
    # Temperature cycle: 0.1, 0.2, 0.35, 0.5
    temps = (0.1, 0.2, 0.35, 0.5)
    temp = temps[cycle_index % len(temps)]
    return inst, tf, temp


class MarketPremiseTheme(StrEnum):
    """Institutional market inefficiency themes (seed presets)."""

    LONDON_SWEEP = "London Open Liquidity Sweep"
    VOLATILITY_EXPANSION = "Donchian Volatility Expansion Breakout"
    SESSION_EXHAUSTION = "Asian Range Mean-Reversion Exhaustion"
    TREND_PULLBACK = "Institutional EMA Retracement Continuation"
    MTF_TREND_CONTINUATION = "Multi-Timeframe Trend Continuation & Sweep Alignment"
    CARRY_VOL_REGIME = "Macroeconomic Carry Volatility Skew Regime"
    SWEEP_BREAK = "Internal Structure Liquidity Sweep & Breakout"
    ASIAN_LIMIT_FADE = "Asian Range Limit Fade"


class TriggerComponent(StrEnum):
    LIQUIDITY_SWEEP = "liquidity_sweep"
    DONCHIAN_BREAKOUT = "donchian_breakout"
    EMA_CROSS = "ema_cross"
    MEAN_REVERSION_BAND = "mean_reversion_band"
    FVG_RETEST = "fvg_retest"
    SWEEP_BREAK = "sweep_break"


class FilterComponent(StrEnum):
    MTF_TREND_BIAS = "mtf_trend_bias"
    RSI_EXHAUSTION = "rsi_exhaustion"
    VOLATILITY_EXPANSION = "volatility_expansion"
    REGIME_FILTER = "regime_filter"


class ExitComponent(StrEnum):
    TRAILING_STOP_ATR = "trailing_stop_atr"
    FIXED_RR_TP_SL = "fixed_rr_tp_sl"
    OPPOSITE_SIGNAL = "opposite_signal"


class SessionComponent(StrEnum):
    ASIAN = "asian_session"
    LONDON_OPEN = "london_open"
    LONDON_NY_OVERLAP = "london_ny_overlap"
    NY_AFTERNOON = "ny_afternoon"
    GLOBAL_24_7 = "global_24_7"


@dataclass(frozen=True)
class CombinatorTheme:
    """An economically coherent combinator theme composed of trigger, filters, exit, and session."""

    trigger: TriggerComponent
    filters: tuple[FilterComponent, ...]
    exit: ExitComponent
    session: SessionComponent
    name: str
    rationale: str

    @property
    def complexity(self) -> int:
        """Total component count (trigger + filters + exit), capped at 3."""
        return 1 + len(self.filters) + (1 if self.exit != ExitComponent.TRAILING_STOP_ATR else 0)


class CombinatorThemeGenerator:
    """Generates economically coherent strategy themes by combining triggers, filters, exits, and sessions.

    Enforces strict institutional economic rules:
    - Asian session: mean-reversion biased (no breakouts).
    - London open: sweep / breakout biased (no range-fade).
    - No contradictory filters (e.g. counter-trend RSI with trend bias without pullback).
    - Complexity capped at 3 components.
    - Preserves the 8 seed institutional presets.
    """

    SEED_PRESETS: tuple[MarketPremiseTheme, ...] = (
        MarketPremiseTheme.LONDON_SWEEP,
        MarketPremiseTheme.VOLATILITY_EXPANSION,
        MarketPremiseTheme.SESSION_EXHAUSTION,
        MarketPremiseTheme.TREND_PULLBACK,
        MarketPremiseTheme.MTF_TREND_CONTINUATION,
        MarketPremiseTheme.CARRY_VOL_REGIME,
        MarketPremiseTheme.SWEEP_BREAK,
        MarketPremiseTheme.ASIAN_LIMIT_FADE,
    )

    @classmethod
    def is_coherent(
        cls,
        trigger: TriggerComponent,
        filters: tuple[FilterComponent, ...],
        exit_comp: ExitComponent,
        session: SessionComponent,
    ) -> bool:
        """Evaluate economic coherence rules."""
        # 1. Complexity cap at 3 components (trigger + 0-1 filter + exit, or trigger + 2 filters + basic exit)
        if 1 + len(filters) > 3:
            return False

        # 2. Asian session coherence: mean-reversion biased, breakouts prohibited
        if session == SessionComponent.ASIAN and trigger in (
            TriggerComponent.DONCHIAN_BREAKOUT,
            TriggerComponent.SWEEP_BREAK,
        ):
            return False

        # 3. London Open coherence: sweep/breakout biased, mean-reversion prohibited
        if (
            session == SessionComponent.LONDON_OPEN
            and trigger == TriggerComponent.MEAN_REVERSION_BAND
        ):
            return False

        # 4. No contradictory filters
        return not (
            FilterComponent.MTF_TREND_BIAS in filters
            and FilterComponent.RSI_EXHAUSTION in filters
            and trigger not in (TriggerComponent.FVG_RETEST, TriggerComponent.EMA_CROSS)
        )

    @classmethod
    def generate_combinator_theme(
        cls,
        trigger: TriggerComponent | None = None,
        session: SessionComponent | None = None,
        seed: int | None = None,
    ) -> CombinatorTheme:
        """Generate a random or seeded economically coherent CombinatorTheme."""
        rng = random.Random(seed)
        triggers = list(TriggerComponent)
        sessions = list(SessionComponent)
        filters_all = list(FilterComponent)
        exits = list(ExitComponent)

        for _ in range(100):
            t = trigger or rng.choice(triggers)
            s = session or rng.choice(sessions)
            e = rng.choice(exits)

            # Choose 0 to 2 filters
            num_filters = rng.choice([0, 1, 2])
            selected_filters = tuple(sorted(rng.sample(filters_all, num_filters)))

            if cls.is_coherent(t, selected_filters, e, s):
                filter_desc = f" filtered by {', '.join(selected_filters)}" if selected_filters else ""
                name = f"{s.value.title()} {t.value.replace('_', ' ').title()}{filter_desc}"
                rationale = (
                    f"Structural institutional setup: {t.value} in {s.value} with "
                    f"{e.value} risk control{filter_desc}."
                )
                return CombinatorTheme(
                    trigger=t,
                    filters=selected_filters,
                    exit=e,
                    session=s,
                    name=name,
                    rationale=rationale,
                )

        # Fallback to seed preset
        preset = cls.SEED_PRESETS[0]
        return CombinatorTheme(
            trigger=TriggerComponent.LIQUIDITY_SWEEP,
            filters=(FilterComponent.MTF_TREND_BIAS,),
            exit=ExitComponent.TRAILING_STOP_ATR,
            session=SessionComponent.LONDON_OPEN,
            name=preset.value,
            rationale="London open liquidity sweep with multi-timeframe bias.",
        )


def check_candidate_novelty(
    spec: StrategySpec,
    existing_structure_hashes: set[str],
    candidate_returns: Sequence[Decimal] | Mapping[int, Decimal] | None = None,
    existing_returns: Mapping[str, Sequence[Decimal] | Mapping[int, Decimal]] | None = None,
    max_correlation_threshold: Decimal = Decimal("0.85"),
) -> tuple[bool, str | None]:
    """Check if candidate has novel structure and return profile before spending WFO compute."""
    # 1. Structure hash uniqueness
    if spec.structure_hash in existing_structure_hashes:
        return False, f"STRUCTURE_HASH_EXISTS_{spec.structure_hash[:12]}"

    # 2. Return correlation uniqueness (quick sanity check)
    if candidate_returns and existing_returns:
        from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker

        tracker = PortfolioCorrelationTracker(correlation_threshold=max_correlation_threshold)
        for ex_key, ex_rets in existing_returns.items():
            tracker.add_strategy(ex_key, ex_rets)

        check = tracker.check_candidate(
            candidate_key=spec.strategy_key,
            candidate_returns=candidate_returns,
            candidate_sharpe=Decimal("1.0"),
        )
        if not check.is_accepted:
            return False, f"CORRELATION_TOO_HIGH_{check.max_correlation_with_existing:.2f}"

    return True, None


@dataclass(frozen=True)
class PrometheusResult:
    """Output packet from a Prometheus hypothesis cycle."""

    hypothesis: HypothesisRegistration
    strategy_spec: StrategySpec
    response_metadata: GeneratedCandidateResponse
    spec_path: Path | None = None


class PrometheusHypothesisEngine:
    """24/7 autonomous hypothesis engine formulating economic premises into StrategySpecs."""

    def __init__(
        self,
        nim_client: NimClient | None = None,
        discord_transport: DiscordTransport | None = None,
        model: NimModel | str = NimModel.DEEP_REASONING,
        ontology_registry: ConceptRegistry | None = None,
    ) -> None:
        self.nim_client = nim_client or NimClient()
        self.discord = discord_transport or get_discord_transport()
        self.model = model
        self.discovery_client = NimDiscoveryClient(self.nim_client, model=self.model)
        self.ontology = ontology_registry or get_default_ontology_registry()

    def get_theme_failure_context(self, theme_title: str) -> str:
        """Query recent funnel rejections and format failure modes to steer next discovery prompt."""
        try:
            from quantara.factory.funnel import FactoryFunnelTracker

            tracker = FactoryFunnelTracker()
            stats = tracker.get_rolling_stats(days=30)
            rejections = stats.get("top_rejections", [])
            if not rejections:
                return ""
            reasons = [f"{r['reason']} ({r['count']}x)" for r in rejections[:3]]
            return (
                f"Previous validation failures observed: {', '.join(reasons)}. "
                f"Ensure parameters and stop distances avoid these known fragility modes."
            )
        except Exception:
            return ""

    def formulate_hypothesis(
        self,
        theme: MarketPremiseTheme | CombinatorTheme | str = MarketPremiseTheme.LONDON_SWEEP,
        instrument: str = "USD/JPY",
        timeframe: str = "M5",
        target_asset_classes: tuple[str, ...] = ("FX", "Macro"),
    ) -> HypothesisRegistration:
        """Create a cryptographically tagged HypothesisRegistration."""
        _validate_symbol_allowed(instrument)

        if isinstance(theme, CombinatorTheme):
            theme_str = theme.name
            rationale = theme.rationale
        elif isinstance(theme, MarketPremiseTheme):
            theme_str = theme.value
            rationales = {
                MarketPremiseTheme.LONDON_SWEEP: (
                    f"Liquidity vacuum sweep on {instrument}: Interbank institutions hunt resting stop "
                    f"orders above/below Asian consolidation range before initiating London trend."
                ),
                MarketPremiseTheme.VOLATILITY_EXPANSION: (
                    f"Volatility compression breakout on {instrument}: Band squeeze precedes "
                    f"institutional momentum expansion during London/New York session overlap."
                ),
                MarketPremiseTheme.SESSION_EXHAUSTION: (
                    f"Mean-reverting liquidity absorption on {instrument}: Extended intraday price "
                    f"reaches statistical exhaustion outside 2-sigma bands during Asian hours."
                ),
                MarketPremiseTheme.TREND_PULLBACK: (
                    f"Order-block trend continuation on {instrument}: High-timeframe momentum pullback "
                    f"retests dynamic EMA support with favorable risk-to-reward ATR stop."
                ),
                MarketPremiseTheme.MTF_TREND_CONTINUATION: (
                    f"Multi-timeframe momentum alignment on {instrument}: Higher-timeframe trend bias "
                    f"filters lower-timeframe liquidity sweep or breakout entries."
                ),
                MarketPremiseTheme.CARRY_VOL_REGIME: (
                    f"Macroeconomic carry yield on {instrument}: Collects positive swap/yield "
                    f"differential while dynamically hedging or exiting when volatility spikes."
                ),
                MarketPremiseTheme.SWEEP_BREAK: (
                    f"Internal structure liquidity sweep and expansion on {instrument}: Price sweeps "
                    f"previous candle extreme to raid resting liquidity, then breaks opposite extreme."
                ),
                MarketPremiseTheme.ASIAN_LIMIT_FADE: (
                    f"Multi-tier liquidity fade on {instrument}: Places 2-tier limit orders outside "
                    f"Asian session high/low to fade institutional liquidity sweeps with asymmetric R:R."
                ),
            }
            rationale = rationales.get(
                theme,
                f"Structural market anomaly on {instrument} exploiting session liquidity dynamics.",
            )
        else:
            theme_str = str(theme)
            rationale = f"Autonomous structural setup for {instrument} targeting {theme_str}."

        return HypothesisRegistration(
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            title=f"{theme_str} [{instrument}]",
            description=f"Autonomous quantitative setup for {instrument} on {timeframe} timeframe.",
            target_asset_classes=target_asset_classes,
            rationale=rationale,
            author="PROMETHEUS-NIM-AI",
        )

    def build_discovery_manifest(
        self,
        hypothesis: HypothesisRegistration,
        instrument: str = "USD/JPY",
        timeframe: str = "M5",
    ) -> DiscoveryPromptManifest:
        """Compile an immutable context prompt manifest with feedback loop injection."""
        _validate_symbol_allowed(instrument)
        ontology_ctx = self.ontology.get_context_for_theme(hypothesis.title, max_concepts=2)
        system_rules = (
            "Strictly enforce exact Decimal stop losses and valid StrategySpec JSON structure."
        )
        if ontology_ctx:
            system_rules += f"\n\nICT Formal Ontology Grounding:\n{ontology_ctx}"

        # Inject feedback loop: what failed before and why
        failure_context = self.get_theme_failure_context(hypothesis.title)
        if failure_context:
            system_rules += f"\n\nAdversarial Feedback Grounding:\n{failure_context}"

        return DiscoveryPromptManifest(
            hypothesis=hypothesis,
            allowed_features=(
                "ema@1.0.0",
                "atr@1.0.0",
                "rsi@1.0.0",
                "donchian@1.0.0",
                "bollinger@1.0.0",
                "fvg@1.0.0",
                "liquidity_sweep@1.0.0",
                "kill_zone@1.0.0",
                "order_block@1.0.0",
                "mtf_bias@1.0.0",
                "mtf_consensus@1.0.0",
                "carry_vol_skew@1.0.0",
                "sweep_break@1.0.0",
                "brooks_pullback@1.0.0",
                "causal_fvg@1.0.0",
                "causal_ob@1.0.0",
                "asian_range_fade@1.0.0",
                "economic_calendar_blackout@1.0.0",
                "session_spread_volatility@1.0.0",
                "dxy_yield_differential@1.0.0",
            ),
            allowed_templates=(
                "standard_single_order@1",
                "signal.ema_cross@1",
                "signal.donchian_breakout@1",
                "signal.ict_2022@1",
                "signal.ict_silver_bullet@1",
                "signal.ict_order_block@1",
                "signal.mtf_consensus@1",
                "signal.sweep_break@1",
                "signal.asian_range_fade@1",
            ),
            allowed_instruments=(instrument,),
            allowed_timeframes=(timeframe,),
            system_rules=system_rules,
            prompt_fingerprint=f"prompt_prometheus_{hypothesis.hypothesis_id.hex[:8]}",
        )

    def synthesize_candidate(
        self,
        theme: MarketPremiseTheme | CombinatorTheme | str = MarketPremiseTheme.LONDON_SWEEP,
        instrument: str = "USD/JPY",
        timeframe: str = "M5",
        temperature: float = 0.2,
    ) -> PrometheusResult:
        """Run an end-to-end hypothesis formulation and StrategySpec compilation cycle."""
        # 1. Formulate economic premise
        hypothesis = self.formulate_hypothesis(theme, instrument, timeframe)
        manifest = self.build_discovery_manifest(hypothesis, instrument, timeframe)

        # 2. Invoke Discovery Agent Adapter with NIM
        config = LLMModelConfig(
            model_name=str(self.model),
            temperature=temperature,
            model_version="prometheus_nim_v1",
        )
        adapter = DiscoveryAgentAdapter(self.discovery_client, config)
        strategy_spec, response_meta = adapter.discover_candidate(manifest)

        # 3. Broadcast to Discord #hypothesis-intake
        self.broadcast_hypothesis(hypothesis, strategy_spec)

        return PrometheusResult(
            hypothesis=hypothesis,
            strategy_spec=strategy_spec,
            response_metadata=response_meta,
        )

    def synthesize_candidates(
        self,
        theme: MarketPremiseTheme | CombinatorTheme | str = MarketPremiseTheme.LONDON_SWEEP,
        instrument: str = "USD/JPY",
        timeframe: str = "M5",
        base_temperature: float = 0.2,
        num_candidates: int = 3,
        existing_hashes: set[str] | None = None,
    ) -> list[PrometheusResult]:
        """Synthesize several candidates per hypothesis and keep distinct ones."""
        results: list[PrometheusResult] = []
        seen_hashes = set(existing_hashes or ())

        for idx in range(num_candidates):
            # Vary temperature slightly per candidate: e.g. 0.2, 0.3, 0.4
            temp = min(0.5, max(0.1, base_temperature + (idx * 0.1)))
            try:
                res = self.synthesize_candidate(
                    theme=theme,
                    instrument=instrument,
                    timeframe=timeframe,
                    temperature=temp,
                )
                h = res.strategy_spec.structure_hash
                if h not in seen_hashes:
                    seen_hashes.add(h)
                    results.append(res)
                else:
                    logger.info("Discarded duplicate candidate with structure_hash: %s", h)
            except Exception as e:
                logger.warning("Candidate synthesis attempt %d failed: %s", idx, e)

        return results

    def propose_mutation(
        self,
        near_miss_spec: StrategySpec,
        lineage_id: UUID,
        search_budget: int = 10,
    ) -> StrategySpec:
        """Propose small structural and parameter variants for near-miss strategies."""
        spec_dict = near_miss_spec.to_dict()
        params = dict(spec_dict.get("parameters", {}))

        # Mutate numeric parameters slightly
        for k, v in list(params.items()):
            try:
                numeric_val = int(v)
                shift = max(1, numeric_val // 5)
                # Randomly nudge up or down
                params[k] = numeric_val + random.choice([-shift, shift])
            except (ValueError, TypeError):
                pass

        spec_dict["parameters"] = params
        mut_id = uuid4().hex[:6]
        spec_dict["strategy_key"] = f"{near_miss_spec.strategy_key}_mut_{mut_id}"
        spec_dict["hypothesis_lineage_id"] = str(lineage_id)
        spec_dict["origin"] = "production"

        from quantara.strategies.spec import parse_strategy_spec

        return parse_strategy_spec(spec_dict)

    def broadcast_hypothesis(
        self,
        hypothesis: HypothesisRegistration,
        spec: StrategySpec,
    ) -> bool:
        """Post the newly registered hypothesis card into Discord #hypothesis-intake."""
        strat_key = spec.strategy_key.lower()
        if (
            strat_key.startswith("mock_")
            or strat_key.startswith("test_")
            or "ai_ema_cross" in strat_key
            or "mock" in strat_key
        ):
            return False

        inst = spec.universe.instruments[0] if spec.universe.instruments else "N/A"
        tf = spec.universe.timeframes[0] if spec.universe.timeframes else "N/A"

        entry_cond = f"{spec.entry.condition.a} {spec.entry.condition.op} {spec.entry.condition.b}"
        stop_desc = f"ATR Multiple (k={spec.exit.stop.k})" if spec.exit.stop else "None"

        embed = {
            "title": f"🧪 PROMETHEUS // Hypothesis Registered: {hypothesis.title}",
            "description": f"*{hypothesis.rationale}*",
            "color": 0x9775FA,
            "fields": [
                {"name": "Strategy Key", "value": f"`{spec.strategy_key}`", "inline": True},
                {"name": "Target Universe", "value": f"`{inst}` ({tf})", "inline": True},
                {
                    "name": "Lineage ID",
                    "value": f"`{hypothesis.hypothesis_lineage_id.hex[:12]}`",
                    "inline": True,
                },
                {"name": "Entry Rule", "value": f"`{entry_cond}`", "inline": True},
                {"name": "Risk Stop Loss", "value": f"`{stop_desc}`", "inline": True},
                {
                    "name": "Pipeline Status",
                    "value": "⏳ Queued for 5-Fold WFO & Placebo Tests",
                    "inline": True,
                },
            ],
            "footer": {"text": "Quantara Governed Alpha Factory (ADR-11 / ADR-13)"},
        }

        return self.discord.post_embed("hypothesis-intake", embed)

    def save_spec_to_disk(self, spec: StrategySpec, output_dir: Path | str) -> Path:
        """Save compiled canonical StrategySpec JSON to disk."""
        out_path = Path(output_dir) / f"{spec.strategy_key}.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(spec.to_json())
        logger.info("Saved StrategySpec to %s", out_path)
        return out_path

    DEFAULT_MULTI_ASSET_UNIVERSE: tuple[str, ...] = (
        "EUR/USD",
        "GBP/USD",
        "USD/JPY",
        "XAU/USD",
        "BTC/USD",
        "ETH/USD",
    )

    def generate_mtf_consensus_specs(
        self,
        instruments: Sequence[str] | None = None,
        timeframe: str = "M15",
    ) -> list[StrategySpec]:
        """Synthesize MTF consensus strategy specs across multi-asset universe (excluding SOL/USD)."""
        target_instruments = (
            list(instruments) if instruments is not None else list(self.DEFAULT_MULTI_ASSET_UNIVERSE)
        )
        for inst in target_instruments:
            _validate_symbol_allowed(inst)

        specs: list[StrategySpec] = []
        for inst in target_instruments:
            hyp = self.formulate_hypothesis(
                theme=MarketPremiseTheme.MTF_TREND_CONTINUATION,
                instrument=inst,
                timeframe=timeframe,
            )
            clean_inst = inst.lower().replace("/", "_").replace("-", "_")
            strat_key = f"mtf_consensus_{clean_inst}"
            spec = build_mtf_consensus_spec(
                strategy_key=strat_key,
                hypothesis_id=hyp.hypothesis_id,
                hypothesis_lineage_id=hyp.hypothesis_lineage_id,
                instruments=(inst,),
                timeframes=(timeframe,),
            )
            specs.append(spec)
        return specs
