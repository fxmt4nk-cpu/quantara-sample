"""Institutional Cost Ledger & Quantitative Unit Economics Engine (Phase 10).

Tracks all operational, infrastructure, data feed, LLM token, and prop evaluation
costs per strategy, per cycle, and across the entire Quantara platform.
Enforces pure Decimal accounting (ADR-12).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from quantara.market_data import _as_decimal

__all__ = [
    "CostCategory",
    "CostLedger",
    "CostLedgerItem",
    "InfrastructureCostConfig",
    "LLMModelPricing",
]


class CostCategory(StrEnum):
    """Categorical classification of platform expenditures."""

    INFRASTRUCTURE = "infrastructure"
    DATA_FEED = "data_feed"
    LLM_INFERENCE = "llm_inference"
    CHALLENGE_FEE = "challenge_fee"
    OTHER = "other"


@dataclass(frozen=True)
class InfrastructureCostConfig:
    """Monthly and daily infrastructure amortization rates."""

    research_node_vps_monthly_usd: Decimal = Decimal("48.00")  # GCP e2-standard-4 (Research Node)
    gateway_node_vps_monthly_usd: Decimal = Decimal("26.00")   # GCP e2-medium (Gateway VPS)
    data_feeds_monthly_usd: Decimal = Decimal("150.00")        # Real-time tick & news subscriptions
    days_per_month: Decimal = Decimal("30.0")

    @property
    def daily_infrastructure_cost_usd(self) -> Decimal:
        """Combined daily fixed operational overhead in USD."""
        monthly_total = (
            self.research_node_vps_monthly_usd
            + self.gateway_node_vps_monthly_usd
            + self.data_feeds_monthly_usd
        )
        return monthly_total / self.days_per_month


@dataclass(frozen=True)
class LLMModelPricing:
    """Token pricing in USD per 1,000,000 tokens."""

    prompt_cost_per_m: Decimal = Decimal("0.50")
    completion_cost_per_m: Decimal = Decimal("1.50")


# Standard benchmark pricing for cognitive research models
DEFAULT_MODEL_PRICING: dict[str, LLMModelPricing] = {
    "nvidia/llama-3.1-nemotron-70b-instruct": LLMModelPricing(
        prompt_cost_per_m=Decimal("0.35"),
        completion_cost_per_m=Decimal("0.40"),
    ),
    "meta/llama-3.3-70b-instruct": LLMModelPricing(
        prompt_cost_per_m=Decimal("0.30"),
        completion_cost_per_m=Decimal("0.40"),
    ),
    "deepseek/deepseek-r1": LLMModelPricing(
        prompt_cost_per_m=Decimal("0.55"),
        completion_cost_per_m=Decimal("2.19"),
    ),
    "hermes-agent": LLMModelPricing(
        prompt_cost_per_m=Decimal("0.50"),
        completion_cost_per_m=Decimal("1.50"),
    ),
    "combo/alpha": LLMModelPricing(
        prompt_cost_per_m=Decimal("0.20"),
        completion_cost_per_m=Decimal("0.20"),
    ),
}


@dataclass(frozen=True)
class CostLedgerItem:
    """Immutable single financial cost transaction."""

    item_id: UUID
    category: CostCategory
    amount_usd: Decimal
    description: str
    strategy_id: str | None = None
    cycle_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class CostLedger:
    """In-memory and persistent cost ledger tracking operational economics."""

    def __init__(
        self,
        infra_config: InfrastructureCostConfig | None = None,
        model_pricing: dict[str, LLMModelPricing] | None = None,
    ) -> None:
        self.infra_config = infra_config or InfrastructureCostConfig()
        self.pricing = model_pricing or dict(DEFAULT_MODEL_PRICING)
        self._items: list[CostLedgerItem] = []

    def record_cost(
        self,
        category: CostCategory,
        amount_usd: Decimal | str | int,
        description: str,
        strategy_id: str | None = None,
        cycle_id: str | None = None,
        created_at: datetime | None = None,
    ) -> CostLedgerItem:
        """Record an explicit platform cost item."""
        amount_dec = _as_decimal(amount_usd, field_name="amount_usd")
        if amount_dec < Decimal("0"):
            raise ValueError(f"Cost amount cannot be negative: {amount_dec}")

        item = CostLedgerItem(
            item_id=uuid4(),
            category=category,
            amount_usd=amount_dec,
            description=description,
            strategy_id=strategy_id,
            cycle_id=cycle_id,
            created_at=created_at or datetime.now(UTC),
        )
        self._items.append(item)
        return item

    def compute_llm_cost(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        model: str,
    ) -> Decimal:
        """Compute exact USD inference cost for a token batch."""
        pricing = self.pricing.get(model, LLMModelPricing())
        one_million = Decimal("1000000")

        prompt_cost = (Decimal(str(prompt_tokens)) / one_million) * pricing.prompt_cost_per_m
        completion_cost = (Decimal(str(completion_tokens)) / one_million) * pricing.completion_cost_per_m
        return prompt_cost + completion_cost

    def record_llm_usage(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        model: str,
        strategy_id: str | None = None,
        cycle_id: str | None = None,
        description: str = "Autonomous LLM Hypothesis Generation",
    ) -> CostLedgerItem:
        """Compute and record token expenditure."""
        cost = self.compute_llm_cost(prompt_tokens, completion_tokens, model)
        desc = f"{description} ({model}: {prompt_tokens}p + {completion_tokens}c tokens)"
        return self.record_cost(
            category=CostCategory.LLM_INFERENCE,
            amount_usd=cost,
            description=desc,
            strategy_id=strategy_id,
            cycle_id=cycle_id,
        )

    def amortize_daily_infrastructure(
        self,
        days: Decimal = Decimal("1.0"),
        date_str: str | None = None,
    ) -> list[CostLedgerItem]:
        """Record daily infrastructure amortization."""
        rate = self.infra_config.daily_infrastructure_cost_usd * days
        desc = f"Infrastructure & Market Data Amortization ({days} day(s))"
        if date_str:
            desc += f" for {date_str}"
        item = self.record_cost(
            category=CostCategory.INFRASTRUCTURE,
            amount_usd=rate,
            description=desc,
        )
        return [item]

    def calculate_strategy_unit_economics(
        self,
        strategy_id: str,
        paper_realized_pnl: Decimal | str | int = Decimal("0"),
    ) -> dict[str, Any]:
        """Calculate total platform costs allocated to a strategy vs paper realized PnL."""
        realized_pnl_dec = _as_decimal(paper_realized_pnl, field_name="paper_realized_pnl")
        matching = [item for item in self._items if item.strategy_id == strategy_id]

        total_cost = sum((item.amount_usd for item in matching), Decimal("0"))
        llm_cost = sum(
            (item.amount_usd for item in matching if item.category == CostCategory.LLM_INFERENCE),
            Decimal("0"),
        )
        challenge_cost = sum(
            (item.amount_usd for item in matching if item.category == CostCategory.CHALLENGE_FEE),
            Decimal("0"),
        )
        net_economic_yield = realized_pnl_dec - total_cost

        return {
            "strategy_id": strategy_id,
            "cost_items_count": len(matching),
            "total_allocated_cost_usd": total_cost,
            "llm_inference_cost_usd": llm_cost,
            "challenge_fees_usd": challenge_cost,
            "realized_paper_pnl_usd": realized_pnl_dec,
            "net_economic_yield_usd": net_economic_yield,
            "is_net_positive": net_economic_yield > Decimal("0"),
        }

    def calculate_factory_economic_summary(
        self,
        total_hypotheses_evaluated: int = 1,
        total_oos_validated: int = 0,
    ) -> dict[str, Any]:
        """Calculate macro platform unit economics across all recorded ledger items."""
        total_burn = sum((item.amount_usd for item in self._items), Decimal("0"))
        by_cat: dict[str, Decimal] = {}
        for cat in CostCategory:
            by_cat[cat.value] = sum(
                (item.amount_usd for item in self._items if item.category == cat),
                Decimal("0"),
            )

        hypo_count = max(total_hypotheses_evaluated, 1)
        cost_per_hypothesis = total_burn / Decimal(str(hypo_count))

        cost_per_validated = (
            total_burn / Decimal(str(total_oos_validated))
            if total_oos_validated > 0
            else Decimal("Infinity")
        )

        return {
            "total_platform_burn_usd": total_burn,
            "burn_by_category_usd": by_cat,
            "total_hypotheses_evaluated": total_hypotheses_evaluated,
            "total_oos_validated": total_oos_validated,
            "cost_per_hypothesis_usd": cost_per_hypothesis,
            "cost_per_validated_strategy_usd": cost_per_validated,
        }
