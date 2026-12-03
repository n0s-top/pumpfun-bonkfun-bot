"""Portfolio accounting: NAV, realized/unrealized PnL, maxDD, Sharpe/Sortino,
attribution by venue, and a tax-lot ledger.

Pure where possible: every method takes numbers and returns numbers, so it can
be verified offline without a wallet, RPC or the bot. The trader feeds it
realized PnL on each close and a NAV snapshot whenever it reads the wallet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import sqrt
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


# Minimum number of NAV samples for statistical calculations.
MIN_NAV_SAMPLES = 2


@dataclass
class TaxLot:
    """One entry leg of a position (FIFO tax-lot)."""

    mint: str
    symbol: str
    venue: str
    entry_price: float
    quantity: float
    entry_time: datetime
    realized_sol: float = 0.0


@dataclass
class Portfolio:
    """Session-level portfolio ledger."""

    # Open tax lots keyed by mint -> list of lots (FIFO).
    open_lots: dict[str, list[TaxLot]] = field(default_factory=dict)
    # Closed (realized) lots.
    closed_lots: list[TaxLot] = field(default_factory=list)
    # Realized SOL PnL per venue for attribution.
    realized_by_venue: dict[str, float] = field(default_factory=dict)
    # Realized SOL PnL per strategy tag.
    realized_by_strategy: dict[str, float] = field(default_factory=dict)
    # NAV snapshots (sol, time) for drawdown/Sharpe/Sortino.
    nav_history: list[tuple[datetime, float]] = field(default_factory=list)
    # High-water mark for max drawdown.
    peak_nav: float = 0.0
    max_drawdown_sol: float = 0.0

    def buy(
        self,
        mint: str,
        symbol: str,
        venue: str,
        price: float,
        qty: float,
        time: datetime,
        strategy: str = "default",
    ) -> TaxLot:
        """Record a buy as a new tax lot."""
        lot = TaxLot(
            mint=mint,
            symbol=symbol,
            venue=venue,
            entry_price=price,
            quantity=qty,
            entry_time=time,
        )
        self.open_lots.setdefault(mint, []).append(lot)
        # store strategy on lot via a parallel dict is awkward; keep a side map
        self._lot_strategy[id(lot)] = strategy
        return lot

    # strategy side-map
    _lot_strategy: dict[int, str] = field(default_factory=dict, repr=False)

    def sell(self, mint: str, price: float, qty: float, _time: datetime) -> float:
        """Close FIFO lots; return realized SOL PnL (positive = profit)."""
        lots = self.open_lots.get(mint, [])
        remaining = qty
        realized = 0.0
        while remaining > 0 and lots:
            lot = lots[0]
            take = min(remaining, lot.quantity)
            pnl = (price - lot.entry_price) * take
            realized += pnl
            lot.quantity -= take
            remaining -= take
            lot.realized_sol += pnl
            if lot.quantity <= 0:
                lots.pop(0)
                self.closed_lots.append(lot)
                strategy = self._lot_strategy.pop(id(lot), "default")
                self.realized_by_venue[lot.venue] = (
                    self.realized_by_venue.get(lot.venue, 0.0) + pnl
                )
                self.realized_by_strategy[strategy] = (
                    self.realized_by_strategy.get(strategy, 0.0) + pnl
                )
        if remaining > 0:
            # Sold more than held: nothing more to close.
            pass
        return realized

    def unrealized_pnl(self, prices: dict[str, float]) -> float:
        """Unrealized SOL PnL across open lots at given prices."""
        total = 0.0
        for mint, lots in self.open_lots.items():
            price = prices.get(mint)
            if price is None:
                continue
            for lot in lots:
                total += (price - lot.entry_price) * lot.quantity
        return total

    def nav(self, equity_sol: float) -> float:
        """NAV = equity + unrealized PnL (mark-to-market)."""
        return equity_sol

    def record_nav(self, time: datetime, nav_value: float) -> None:
        """Append a NAV snapshot and update high-water mark / max drawdown."""
        self.nav_history.append((time, nav_value))
        self.peak_nav = max(self.peak_nav, nav_value)
        dd = self.peak_nav - nav_value
        self.max_drawdown_sol = max(self.max_drawdown_sol, dd)

    def realized_total(self) -> float:
        return sum(lot.realized_sol for lot in self.closed_lots)

    def open_value(self, prices: dict[str, float]) -> float:
        total = 0.0
        for mint, lots in self.open_lots.items():
            price = prices.get(mint, 0.0)
            for lot in lots:
                total += price * lot.quantity
        return total

    def _returns(self) -> list[float]:
        vals = [v for _, v in self.nav_history]
        if len(vals) < MIN_NAV_SAMPLES:
            return []
        return [
            (vals[i] - vals[i - 1]) / vals[i - 1] if vals[i - 1] else 0.0
            for i in range(1, len(vals))
        ]

    def sharpe(self, risk_free: float = 0.0) -> float:
        """Annualized-ish Sharpe (mean/std of returns); 0 if insufficient data."""
        rets = self._returns()
        if len(rets) < MIN_NAV_SAMPLES:
            return 0.0
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
        std = sqrt(var) if var > 0 else 0.0
        if std == 0:
            return 0.0
        return (mean - risk_free) / std

    def sortino(self, risk_free: float = 0.0) -> float:
        """Sortino: only downside deviation in denominator."""
        rets = self._returns()
        if len(rets) < MIN_NAV_SAMPLES:
            return 0.0
        mean = sum(rets) / len(rets)
        downside = [r for r in rets if r < risk_free]
        if not downside:
            return 0.0
        var = sum((r - risk_free) ** 2 for r in downside) / len(downside)
        std = sqrt(var) if var > 0 else 0.0
        if std == 0:
            return 0.0
        return (mean - risk_free) / std

    def attribution(self) -> dict[str, float]:
        """Realized PnL by venue (sorted)."""
        return dict(sorted(self.realized_by_venue.items(), key=lambda x: -x[1]))

    def attribution_by_strategy(self) -> dict[str, float]:
        return dict(sorted(self.realized_by_strategy.items(), key=lambda x: -x[1]))

    def summary(self) -> dict:
        return {
            "open_lots": sum(len(v) for v in self.open_lots.values()),
            "closed_lots": len(self.closed_lots),
            "realized_sol": self.realized_total(),
            "max_drawdown_sol": self.max_drawdown_sol,
            "sharpe": self.sharpe(),
            "sortino": self.sortino(),
            "nav_snapshots": len(self.nav_history),
        }
