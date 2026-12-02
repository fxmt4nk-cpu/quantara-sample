"""Multi-armed bandit allocator, near-miss mutator, and candidate deduplicator for Alpha Factory.

Replaces static round-robin with Bayesian Thompson sampling / UCB exploration over
(instrument, timeframe, theme) research cells. Enforces an exploration floor (>= 20%),
per-cell allocation caps, ADR-33 fleet diversity caps, and the absolute SOL ban.
"""

from __future__ import annotations

import json
import logging
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantara.validation.ledger import LineageMultiplicityTracker

logger = logging.getLogger("quantara.factory.bandit")

DEFAULT_SYMBOLS: list[str] = [
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
]

DEFAULT_TIMEFRAMES: list[str] = ["15m", "1h", "5m"]

CANONICAL_THEMES: list[str] = [
    "LONDON_OPEN_LIQUIDITY_SWEEP",
    "ASIAN_RANGE_MEAN_REVERSION",
    "TREND_PULLBACK",
    "VOLATILITY_EXPANSION",
    "MTF_TREND_CONTINUATION",
    "CARRY_VOL_REGIME",
    "SWEEP_BREAK",
    "ASIAN_LIMIT_FADE",
]

DEFAULT_THEMES: list[str] = list(CANONICAL_THEMES)


def get_compatible_themes_for_symbol(symbol: str) -> list[str]:
    """Return all institutionally sound themes compatible with instrument.

    - EUR/USD, GBP/USD: all 8 themes.
    - USD/JPY: all except pure European session sweeps.
    - XAU/USD: London sweep, trend pullback, volatility expansion, carry/regime, sweep breakout.
    - BTC/USD, ETH/USD: 24/7 continuous regimes (no session-bound starvation).
    """
    sym_u = symbol.upper().replace("/", "").replace("_", "")
    if sym_u in ("BTCUSD", "ETHUSD", "BTC", "ETH"):
        return [
            "TREND_PULLBACK",
            "VOLATILITY_EXPANSION",
            "MTF_TREND_CONTINUATION",
            "CARRY_VOL_REGIME",
            "SWEEP_BREAK",
        ]
    if "XAU" in sym_u or "GOLD" in sym_u:
        return [
            "LONDON_OPEN_LIQUIDITY_SWEEP",
            "TREND_PULLBACK",
            "VOLATILITY_EXPANSION",
            "CARRY_VOL_REGIME",
            "SWEEP_BREAK",
        ]
    if "JPY" in sym_u:
        return [
            "ASIAN_RANGE_MEAN_REVERSION",
            "TREND_PULLBACK",
            "VOLATILITY_EXPANSION",
            "MTF_TREND_CONTINUATION",
            "CARRY_VOL_REGIME",
            "SWEEP_BREAK",
            "ASIAN_LIMIT_FADE",
        ]
    # EUR/USD, GBP/USD, and other FX pairs
    return list(CANONICAL_THEMES)


@dataclass(frozen=True, slots=True)
class ResearchCell:
    """Atomic research allocation cell."""

    symbol: str
    timeframe: str
    theme: str

    def __post_init__(self) -> None:
        sym_clean = self.symbol.upper().replace("/", "").replace("_", "")
        if sym_clean in ("SOL", "SOLUSD", "SOLUSDT"):
            raise ValueError(f"Symbol '{self.symbol}' is unconditionally banned by Quantara trading rules.")

    @property
    def cell_key(self) -> str:
        return f"{self.symbol}|{self.timeframe.lower()}|{self.theme.upper()}"

    @classmethod
    def from_key(cls, key: str) -> ResearchCell:
        parts = key.split("|")
        if len(parts) != 3:
            raise ValueError(f"Invalid cell key: {key}")
        return cls(symbol=parts[0], timeframe=parts[1], theme=parts[2])


@dataclass
class CellStats:
    """Historical trial statistics for a research cell."""

    pulls: int = 0
    total_reward: float = 0.0
    alpha: float = 1.0  # Beta prior success parameter
    beta: float = 1.0   # Beta prior failure parameter
    last_pulled: str | None = None


class CellBanditAllocator:
    """Bayesian Thompson Sampling allocator over research cells with exploration floor."""

    def __init__(
        self,
        cells: list[ResearchCell] | None = None,
        exploration_floor: float = 0.20,
        max_cell_share: float = 0.30,
        persistence_path: Path | str | None = None,
        seed: int | None = None,
    ) -> None:
        self.exploration_floor = max(0.20, exploration_floor)
        self.max_cell_share = max_cell_share
        self.persistence_path = Path(persistence_path) if persistence_path else None
        self._rng = random.Random(seed)

        self.cells: list[ResearchCell] = []
        if cells:
            for c in cells:
                # Triggers __post_init__ validation (SOL ban)
                self.cells.append(ResearchCell(symbol=c.symbol, timeframe=c.timeframe, theme=c.theme))
        else:
            self.cells = self._generate_default_grid()

        self.stats: dict[str, CellStats] = {c.cell_key: CellStats() for c in self.cells}
        self.total_pulls: int = 0
        self._load_state()

    @staticmethod
    def _generate_default_grid() -> list[ResearchCell]:
        grid: list[ResearchCell] = []
        for sym in DEFAULT_SYMBOLS:
            themes = get_compatible_themes_for_symbol(sym)
            for tf in DEFAULT_TIMEFRAMES:
                for th in themes:
                    grid.append(ResearchCell(symbol=sym, timeframe=tf, theme=th))
        return grid

    @staticmethod
    def compute_reward(
        gates_passed: int = 0,
        total_gates: int = 5,
        wfo_efficiency: float = 0.0,
        total_trades: int = 0,
        is_promoted: bool = False,
        placebo_margin: float = 0.0,
        preflight_passed: bool = False,
        fold_sharpe_positive: bool = False,
        wfo_passed: bool = False,
    ) -> float:
        """Compute tiered reward according to institutional near-miss policy.

        - zero signals: reward = 0.0
        - preflight pass: reward = 0.1
        - fold Sharpe > 0: reward = 0.3
        - WFO pass: reward = 1.0
        """
        if total_trades == 0 and not preflight_passed:
            return 0.0

        if wfo_passed or is_promoted:
            return 1.0

        if fold_sharpe_positive:
            return 0.3

        if preflight_passed or total_trades >= 30:
            return 0.1

        # Fallback continuous component scoring if intermediate
        gate_score = min(1.0, max(0.0, gates_passed / float(max(1, total_gates))))
        wfo_score = min(1.0, max(0.0, wfo_efficiency))
        trade_score = min(1.0, max(0.0, total_trades / 30.0))
        promo_score = 1.0 if is_promoted else 0.0

        reward = (
            0.35 * gate_score
            + 0.25 * wfo_score
            + 0.20 * trade_score
            + 0.20 * promo_score
        )
        return round(min(1.0, max(0.0, reward)), 4)

    def select_cell(self) -> ResearchCell:
        """Select next research cell using Thompson Sampling with epsilon-exploration floor."""
        if not self.cells:
            raise RuntimeError("No eligible research cells configured in bandit allocator.")

        # Filter out cells that have exceeded the max allocation cap (if total pulls >= 20)
        eligible_cells = self.cells
        if self.total_pulls >= 20:
            uncapped = [
                c for c in self.cells
                if (self.stats[c.cell_key].pulls / float(self.total_pulls)) < self.max_cell_share
            ]
            if uncapped:
                eligible_cells = uncapped

        # Exploration branch: pick uniformly at random
        if self._rng.random() < self.exploration_floor:
            chosen = self._rng.choice(eligible_cells)
            logger.debug("Bandit exploration selected cell: %s", chosen.cell_key)
            return chosen

        # Exploitation branch: Thompson sampling via Beta distributions
        best_cell = eligible_cells[0]
        best_sample = -1.0

        for cell in eligible_cells:
            st = self.stats[cell.cell_key]
            # Sample from Beta(alpha, beta)
            sample = self._rng.betavariate(st.alpha, st.beta)
            if sample > best_sample:
                best_sample = sample
                best_cell = cell

        logger.debug(
            "Bandit exploitation selected cell: %s (sample: %.3f)",
            best_cell.cell_key,
            best_sample,
        )
        return best_cell

    def record_outcome(self, cell: ResearchCell, reward: float) -> None:
        """Update posterior distributions and pull counts."""
        key = cell.cell_key
        if key not in self.stats:
            self.stats[key] = CellStats()

        st = self.stats[key]
        st.pulls += 1
        st.total_reward += reward
        self.total_pulls += 1

        # Pseudo-Bernoulli update: reward in [0, 1] updates alpha and beta
        st.alpha += reward
        st.beta += (1.0 - reward)
        st.last_pulled = datetime.now(UTC).isoformat()

        self._save_state()

    def get_allocation_distribution(self) -> dict[str, float]:
        """Return percentage of total pulls per cell."""
        if self.total_pulls == 0:
            return {c.cell_key: 0.0 for c in self.cells}
        return {
            key: round(st.pulls / float(self.total_pulls), 4)
            for key, st in self.stats.items()
        }

    def _save_state(self) -> None:
        if not self.persistence_path:
            return
        try:
            self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "total_pulls": self.total_pulls,
                "stats": {k: asdict(v) for k, v in self.stats.items()},
            }
            with open(self.persistence_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception as e:
            logger.warning("Could not persist bandit state to %s: %s", self.persistence_path, e)

    def _load_state(self) -> None:
        if not self.persistence_path or not self.persistence_path.exists():
            return
        try:
            with open(self.persistence_path, encoding="utf-8") as f:
                data = json.load(f)
            self.total_pulls = data.get("total_pulls", 0)
            loaded_stats = data.get("stats", {})
            for k, s_dict in loaded_stats.items():
                if k in self.stats:
                    self.stats[k] = CellStats(**s_dict)
        except Exception as e:
            logger.warning("Could not load bandit state from %s: %s", self.persistence_path, e)


class NearMissMutator:
    """Generate small, bounded parameter mutations for candidates passing >= 3 gates."""

    def __init__(self, tracker: LineageMultiplicityTracker | None = None, seed: int | None = None) -> None:
        self.tracker = tracker
        self._rng = random.Random(seed)

    def mutate_parameters(
        self,
        parameters: dict[str, Any],
        parameter_bounds: dict[str, tuple[float, float]],
        mutation_rate: float = 0.15,
        partition_epoch: str = "DEFAULT-EPOCH",
    ) -> dict[str, Any]:
        """Apply bounded ±15% perturbations to numeric parameters and record in multiplicity tracker."""
        mutated = dict(parameters)

        for key, val in parameters.items():
            if isinstance(val, (int, float)) and key in parameter_bounds:
                low, high = parameter_bounds[key]
                step = (high - low) * mutation_rate
                # Perturb randomly within bounds
                delta = self._rng.uniform(-step, step)
                new_val = val + delta
                new_val = max(low, min(high, new_val))
                if isinstance(val, int):
                    mutated[key] = int(round(new_val))
                else:
                    mutated[key] = round(new_val, 4)

        # Register mutation in global multiplicity tracker
        if self.tracker:
            self.tracker.record_epoch_trial(partition_epoch)

        return mutated


class CandidateDeduplicator:
    """Enforce uniqueness of strategy specs and fleet diversity caps (ADR-33)."""

    def __init__(self, max_archetype_share: float = 0.30) -> None:
        self.max_archetype_share = max_archetype_share
        self.seen_structures: set[str] = set()
        self.seen_params: set[str] = set()
        self.seen_pairs: set[tuple[str, str]] = set()
        self.archetype_counts: dict[str, int] = {}
        self.total_candidates: int = 0

    def is_duplicate(self, structure_hash: str, params_hash: str) -> bool:
        """Check if identical (structure_hash, params_hash) pair has already been evaluated."""
        return (structure_hash, params_hash) in self.seen_pairs

    def can_enroll_archetype(self, archetype: str) -> bool:
        """Enforce ADR-33: no archetype may exceed 30% of total candidate fleet."""
        if self.total_candidates < 5:
            return True
        curr_count = self.archetype_counts.get(archetype.upper(), 0)
        share = curr_count / float(self.total_candidates)
        return share < self.max_archetype_share

    def register_candidate(self, structure_hash: str, params_hash: str, archetype: str) -> None:
        """Register a unique candidate in the fleet diversity ledger."""
        self.seen_structures.add(structure_hash)
        self.seen_params.add(params_hash)
        self.seen_pairs.add((structure_hash, params_hash))
        arch = archetype.upper()
        self.archetype_counts[arch] = self.archetype_counts.get(arch, 0) + 1
        self.total_candidates += 1
