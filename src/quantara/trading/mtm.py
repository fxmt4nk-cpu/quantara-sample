"""Realtime Mark-to-Market (MTM) P&L Engine and Drawdown Watchdog (Phase 7)."""

from __future__ import annotations

from decimal import Decimal

from quantara.control.store import AccountProfile, PositionRecord

__all__ = ["MarkToMarketEngine", "MTMReport"]


class MTMReport:
    """Snapshot of portfolio mark-to-market state after tick/bar evaluation."""

    def __init__(
        self,
        equity: Decimal,
        balance: Decimal,
        unrealized_pnl: Decimal,
        peak_equity: Decimal,
        drawdown_pct: Decimal,
        is_drawdown_breached: bool,
    ) -> None:
        self.equity = equity
        self.balance = balance
        self.unrealized_pnl = unrealized_pnl
        self.peak_equity = peak_equity
        self.drawdown_pct = drawdown_pct
        self.is_drawdown_breached = is_drawdown_breached


class MarkToMarketEngine:
    """Dynamically marks open positions to market and checks drawdown breaches."""

    def __init__(self, initial_equity: Decimal | None = None) -> None:
        self.mark_prices: dict[str, Decimal] = {}
        self.peak_equity: Decimal = initial_equity or Decimal("0.00")

    def update_mark_price(self, symbol: str, price: Decimal) -> None:
        """Update the latest verified market price for an asset."""
        self.mark_prices[symbol] = price

    def reset_peak_equity(self, equity: Decimal) -> None:
        """Reset the peak equity baseline (e.g. on live broker synchronization)."""
        self.peak_equity = equity

    def mark_positions(
        self,
        positions: dict[str, PositionRecord],
        account: AccountProfile,
        max_drawdown_pct: Decimal = Decimal("0.10"),
    ) -> MTMReport:
        """Evaluate open positions against latest market prices.

        Updates position mark_price and unrealized_pnl in place,
        recalculates account equity, and triggers drawdown warning/breach.
        """
        total_unrealized = Decimal("0.00")

        for pos in positions.values():
            if pos.symbol in self.mark_prices:
                mark = self.mark_prices[pos.symbol]
                pos.mark_price = mark

                if pos.account != "ACC-VANTAGE":
                    if pos.side.upper() == "LONG":
                        pos.unrealized_pnl = (mark - pos.entry_price) * pos.quantity
                    elif pos.side.upper() == "SHORT":
                        pos.unrealized_pnl = (pos.entry_price - mark) * pos.quantity
                    else:
                        pos.unrealized_pnl = Decimal("0.00")

            if pos.account == account.account_id:
                total_unrealized += pos.unrealized_pnl

        # If live broker sync already populated equity, honor it if positive
        if account.account_id == "ACC-VANTAGE" and account.equity > Decimal("0.00"):
            new_equity = account.equity
        else:
            new_equity = account.balance + total_unrealized
            account.equity = new_equity

        # Track High Water Mark (HWM)
        if self.peak_equity <= Decimal("0.00") or new_equity > self.peak_equity:
            self.peak_equity = new_equity

        # Calculate current drawdown against peak equity
        if self.peak_equity > Decimal("0.00"):
            drawdown_pct = (self.peak_equity - new_equity) / self.peak_equity
        else:
            drawdown_pct = Decimal("0.00")

        is_breached = drawdown_pct >= max_drawdown_pct

        return MTMReport(
            equity=new_equity,
            balance=account.balance,
            unrealized_pnl=total_unrealized,
            peak_equity=self.peak_equity,
            drawdown_pct=drawdown_pct,
            is_drawdown_breached=is_breached,
        )
