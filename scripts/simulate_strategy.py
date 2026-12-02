#!/usr/bin/env python3
"""CLI Strategy Simulator & Backtesting Validator for Quantara / Hermes Agent.

Validates StrategySpec (ADR-11) and executes authoritative simulation (Milestone M2),
returning exact metrics and validation status as structured JSON.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.errors import StrategySpecError
from quantara.strategies.spec import parse_strategy_spec


def generate_regime_candles(
    count: int = 400,
    regime: str = "trending",
    base_price: Decimal = Decimal("100.0"),
    step: Decimal = Decimal("2.0"),
    spec_id: UUID | None = None,
) -> tuple[NormalizedCandle, ...]:
    """Generate realistic candle series across different regimes."""
    candles = []
    base_dt = datetime.now(UTC) - timedelta(hours=count)
    price = base_price
    inst_id = UUID("11111111-1111-4111-8111-111111111111")
    s_id = spec_id or UUID("22222222-2222-4222-8222-222222222222")
    src_id = UUID("33333333-3333-4333-8333-333333333333")
    map_id = UUID("44444444-4444-4444-8444-444444444444")
    run_id = UUID("55555555-5555-4555-8555-555555555555")

    for i in range(count):
        if regime == "trending":
            # Extended trending waves with minor pullbacks
            if (i // 15) % 2 == 0:
                price += step * Decimal("1.5")
            else:
                price -= step * Decimal("0.6")
        elif regime == "breakout":
            # Flat consolidation followed by major momentum surges
            if i % 50 < 35:
                price += (Decimal(str(i % 5)) - Decimal("2.0")) * Decimal("0.1")
            else:
                price += step * Decimal("2.5")
        else:  # "ranging"
            if (i // 8) % 2 == 0:
                price += step * Decimal("1.2")
            else:
                price -= step * Decimal("1.2")

        start = base_dt + timedelta(hours=i)
        end = start + timedelta(hours=1)
        spread = step * Decimal("0.6")
        c_open = price
        is_bull = (i // (15 if regime == "trending" else 8)) % 2 == 0
        c_close = price + (step * Decimal("0.4") if is_bull else -step * Decimal("0.4"))
        c_high = max(c_open, c_close) + spread
        c_low = min(c_open, c_close) - spread

        candles.append(
            NormalizedCandle(
                instrument_id=inst_id,
                specification_id=s_id,
                source_id=src_id,
                mapping_id=map_id,
                run_id=run_id,
                timeframe=Timeframe.H1,
                bar_start_ns=int(start.timestamp() * 1e9),
                bar_end_ns=int(end.timestamp() * 1e9),
                open=c_open,
                high=c_high,
                low=c_low,
                close=c_close,
                volume=Decimal("150.0"),
                volume_unit=VolumeUnit.BASE,
                availability_time=end,
                ingestion_time=end,
            )
        )
    return tuple(candles)


def calculate_sharpe(returns: tuple[Decimal, ...]) -> Decimal:
    """Compute annualized Sharpe ratio from trade returns."""
    if len(returns) < 2:
        return Decimal("0.0")
    float_returns = [float(r) for r in returns]
    n = len(float_returns)
    mean_ret = math.fsum(float_returns) / n
    variance = math.fsum((x - mean_ret) ** 2 for x in float_returns) / (n - 1)
    std_dev = math.sqrt(variance)
    if std_dev <= 0:
        return Decimal("0.0")
    return Decimal(str(round((mean_ret / std_dev) * math.sqrt(252), 4)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantara Strategy Simulator")
    parser.add_argument("--spec", type=str, help="Path to StrategySpec JSON file")
    parser.add_argument("--spec-json", type=str, help="Raw StrategySpec JSON string")
    parser.add_argument(
        "--regime", type=str, default="trending", choices=["trending", "ranging", "breakout"]
    )
    parser.add_argument("--bars", type=int, default=400, help="Number of candle bars")
    parser.add_argument(
        "--min-sharpe", type=float, default=1.0, help="Minimum acceptable Sharpe ratio"
    )
    parser.add_argument(
        "--max-dd", type=float, default=20.0, help="Maximum acceptable drawdown percent"
    )
    args = parser.parse_args()

    # 1. Read spec JSON
    if args.spec:
        spec_text = Path(args.spec).read_text(encoding="utf-8")
    elif args.spec_json:
        spec_text = args.spec_json
    elif not sys.stdin.isatty():
        spec_text = sys.stdin.read()
    else:
        print(
            json.dumps({"error": "No StrategySpec provided. Use --spec or pipe JSON via stdin."}),
            file=sys.stderr,
        )
        sys.exit(1)

    # 2. Parse and validate spec
    try:
        spec = parse_strategy_spec(spec_text)
    except StrategySpecError as exc:
        result = {
            "valid_spec": False,
            "error": str(exc),
            "state": "SCHEMA_REJECTED",
        }
        print(json.dumps(result, indent=2))
        sys.exit(2)

    # 3. Build instrument and candles
    instrument = InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.10"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )
    candles = generate_regime_candles(
        count=args.bars,
        regime=args.regime,
        spec_id=instrument.specification_id,
    )

    # 4. Run authoritative simulator
    sim = AuthoritativeSimulator()
    sim_res = sim.run(spec, candles, instrument)
    metrics = sim_res.metrics

    sharpe = calculate_sharpe(sim_res.trade_returns)
    dd_pct = metrics.max_drawdown_pct * Decimal("100.0")

    passed = (
        metrics.total_trades >= 3
        and sharpe >= Decimal(str(args.min_sharpe))
        and dd_pct <= Decimal(str(args.max_dd))
        and metrics.net_pnl > Decimal("0")
    )

    output = {
        "strategy_key": spec.strategy_key,
        "strategy_id": spec.strategy_id,
        "structure_hash": spec.structure_hash,
        "params_hash": spec.params_hash,
        "valid_spec": True,
        "state": "PASSED" if passed else "FAILED",
        "regime": args.regime,
        "bars_tested": len(candles),
        "total_trades": metrics.total_trades,
        "winning_trades": metrics.winning_trades,
        "losing_trades": metrics.losing_trades,
        "win_rate": f"{float(metrics.win_rate):.2%}",
        "net_pnl": f"${float(metrics.net_pnl):.2f}",
        "total_return": f"{float(metrics.total_return_pct):.2%}",
        "max_drawdown_pct": f"{float(dd_pct):.2f}%",
        "sharpe_ratio": float(sharpe),
        "profit_factor": float(metrics.profit_factor)
        if metrics.profit_factor is not None
        else None,
    }

    print(json.dumps(output, indent=2))
    sys.exit(0 if passed else 3)


if __name__ == "__main__":
    main()
