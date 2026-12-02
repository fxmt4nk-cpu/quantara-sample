"""Unit tests for Multi-Strategy Joint Kelly Covariance Allocator (ADR-12, ADR-18, ADR-31)."""

from decimal import Decimal
import pytest

from quantara.portfolio.governor import PortfolioCapitalGovernor
from quantara.risk.kelly.covariance import (
    JointKellyAllocationRequest,
    JointKellyAllocationResult,
    JointKellyEngine,
)


def test_joint_kelly_uncorrelated_assets() -> None:
    engine = JointKellyEngine()
    # 2 assets: Asset A (mu=0.04, var=0.04), Asset B (mu=0.08, var=0.04), cov=0
    req = JointKellyAllocationRequest(
        strategy_ids=("mtf_eurusd", "mtf_xauusd"),
        expected_returns=(Decimal("0.04"), Decimal("0.08")),
        covariance_matrix=(
            (Decimal("0.04"), Decimal("0.00")),
            (Decimal("0.00"), Decimal("0.04")),
        ),
        fractional_multiplier=Decimal("0.25"),
        max_individual_allocation=Decimal("0.50"),
        max_gross_leverage=Decimal("1.00"),
        shrinkage_factor=Decimal("0.00"),  # No shrinkage for exact math test
    )
    result = engine.calculate_joint_allocation(req)

    # Unconstrained Kelly: F* = [0.04/0.04, 0.08/0.04] = [1.0, 2.0]
    # Fractional (0.25): [0.25, 0.50]
    assert result.unconstrained_kelly["mtf_eurusd"] == Decimal("1.0000")
    assert result.unconstrained_kelly["mtf_xauusd"] == Decimal("2.0000")
    assert result.strategy_allocations["mtf_eurusd"] == Decimal("0.2500")
    assert result.strategy_allocations["mtf_xauusd"] == Decimal("0.5000")
    assert result.gross_leverage == Decimal("0.7500")


def test_joint_kelly_correlated_assets_trims_exposure() -> None:
    engine = JointKellyEngine()
    # 2 highly correlated assets (EUR/USD and GBP/USD with corr ~ 0.8)
    # var = 0.04, cov = 0.032
    req = JointKellyAllocationRequest(
        strategy_ids=("mtf_eurusd", "mtf_gbpusd"),
        expected_returns=(Decimal("0.04"), Decimal("0.04")),
        covariance_matrix=(
            (Decimal("0.04"), Decimal("0.032")),
            (Decimal("0.032"), Decimal("0.04")),
        ),
        fractional_multiplier=Decimal("0.25"),
        max_individual_allocation=Decimal("0.50"),
        shrinkage_factor=Decimal("0.05"),
    )
    result = engine.calculate_joint_allocation(req)

    # Because assets are highly correlated, individual allocation is lower than uncorrelated case
    # Uncorrelated was 0.2500 each; correlated drops to ~0.138
    assert result.strategy_allocations["mtf_eurusd"] < Decimal("0.2500")
    assert result.strategy_allocations["mtf_gbpusd"] < Decimal("0.2500")
    assert result.gross_leverage < Decimal("0.5000")


def test_joint_kelly_gross_leverage_ceiling() -> None:
    engine = JointKellyEngine()
    # High return setup that requests > 100% capital
    req = JointKellyAllocationRequest(
        strategy_ids=("mtf_eurusd", "mtf_xauusd"),
        expected_returns=(Decimal("0.20"), Decimal("0.30")),
        covariance_matrix=(
            (Decimal("0.01"), Decimal("0.00")),
            (Decimal("0.00"), Decimal("0.01")),
        ),
        fractional_multiplier=Decimal("0.50"),
        max_individual_allocation=Decimal("0.80"),
        max_gross_leverage=Decimal("1.00"),  # Strict leverage limit
    )
    result = engine.calculate_joint_allocation(req)

    # Gross leverage must be strictly clamped to <= 1.0000
    assert result.gross_leverage <= Decimal("1.0000")
    assert sum(result.strategy_allocations.values()) <= Decimal("1.0000")


def test_joint_kelly_negative_return_clamped_to_zero() -> None:
    engine = JointKellyEngine()
    req = JointKellyAllocationRequest(
        strategy_ids=("mtf_winning", "mtf_losing"),
        expected_returns=(Decimal("0.05"), Decimal("-0.03")),
        covariance_matrix=(
            (Decimal("0.04"), Decimal("0.00")),
            (Decimal("0.00"), Decimal("0.04")),
        ),
        fractional_multiplier=Decimal("0.25"),
    )
    result = engine.calculate_joint_allocation(req)

    assert result.strategy_allocations["mtf_winning"] > Decimal("0.0000")
    assert result.strategy_allocations["mtf_losing"] == Decimal("0.0000")


def test_estimate_covariance_matrix() -> None:
    engine = JointKellyEngine()
    # 5 time steps, 2 assets
    returns = [
        [Decimal("0.01"), Decimal("0.02")],
        [Decimal("-0.01"), Decimal("-0.02")],
        [Decimal("0.02"), Decimal("0.03")],
        [Decimal("-0.02"), Decimal("-0.01")],
        [Decimal("0.00"), Decimal("0.01")],
    ]
    cov = engine.estimate_covariance_matrix(returns)

    assert len(cov) == 2
    assert len(cov[0]) == 2
    # Diagonal must be positive variances
    assert cov[0][0] > Decimal("0")
    assert cov[1][1] > Decimal("0")
    # Symmetry: cov(A, B) == cov(B, A)
    assert cov[0][1] == cov[1][0]


def test_portfolio_governor_allocate_joint_kelly_integration() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("100000.00"))
    res = governor.allocate_joint_kelly(
        strategy_ids=["mtf_eurusd", "mtf_xauusd", "mtf_btcusd"],
        expected_returns=[Decimal("0.03"), Decimal("0.05"), Decimal("0.08")],
        covariance_matrix=[
            [Decimal("0.04"), Decimal("0.005"), Decimal("0.002")],
            [Decimal("0.005"), Decimal("0.05"), Decimal("0.001")],
            [Decimal("0.002"), Decimal("0.001"), Decimal("0.09")],
        ],
        fractional_multiplier=Decimal("0.25"),
        max_individual_allocation=Decimal("0.20"),
    )

    assert isinstance(res, JointKellyAllocationResult)
    assert len(res.strategy_allocations) == 3
    for sid, alloc in res.strategy_allocations.items():
        assert alloc >= Decimal("0.0000")
        assert alloc <= Decimal("0.2000")
    assert res.gross_leverage <= Decimal("1.0000")


def test_sol_usd_strictly_rejected_in_joint_kelly() -> None:
    engine = JointKellyEngine()

    with pytest.raises(ValueError, match="Strictly excluded"):
        JointKellyAllocationRequest(
            strategy_ids=("mtf_eurusd", "mtf_solusd"),
            expected_returns=(Decimal("0.04"), Decimal("0.08")),
            covariance_matrix=((Decimal("0.04"), Decimal("0.00")), (Decimal("0.00"), Decimal("0.04"))),
        )

    with pytest.raises(ValueError, match="Strictly excluded"):
        JointKellyAllocationRequest(
            strategy_ids=("SOL/USD_breakout",),
            expected_returns=(Decimal("0.05"),),
            covariance_matrix=((Decimal("0.04"),),),
        )

    governor = PortfolioCapitalGovernor(account_equity=Decimal("100000.00"))
    with pytest.raises(ValueError, match="Strictly excluded"):
        governor.allocate_joint_kelly(
            strategy_ids=["mtf_eurusd", "sol_trend"],
            expected_returns=[Decimal("0.04"), Decimal("0.08")],
            covariance_matrix=[[Decimal("0.04"), Decimal("0.00")], [Decimal("0.00"), Decimal("0.04")]],
        )
