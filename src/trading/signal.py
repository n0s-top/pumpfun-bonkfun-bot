"""Signal & backtest helpers: token scorer, dev-wallet rug history, replay engine.

Pure where possible: scoring and replay take numbers and return numbers, so
they can be verified offline without a wallet, RPC or the bot. The trader
feeds them recorded trade streams and creator history.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

# pump.fun pool fee each way (1.25%).
POOL_FEE = 0.0125

# Risk scoring: creator with more than this many launches gets extra risk points.
MAX_LAUNCHES_FOR_RISK_SCORE = 5


def tokens_received(
    sol_in_pool: float, tokens_in_pool: float, sol_spent: float
) -> float:
    """Tokens actually received for `sol_spent`, fee applied."""
    if sol_in_pool <= 0 or tokens_in_pool <= 0 or sol_spent <= 0:
        return 0.0
    after_fee = sol_spent * (1 - POOL_FEE)
    k = sol_in_pool * tokens_in_pool
    return tokens_in_pool - k / (sol_in_pool + after_fee)


def sol_received(
    sol_in_pool: float, tokens_in_pool: float, tokens_sold: float
) -> float:
    """SOL actually received for `tokens_sold`, fee applied."""
    if sol_in_pool <= 0 or tokens_in_pool <= 0 or tokens_sold <= 0:
        return 0.0
    k = sol_in_pool * tokens_in_pool
    new_sol = (
        k / (tokens_in_pool - tokens_sold) if tokens_in_pool > tokens_sold else 0.0
    )
    if new_sol <= 0:
        return 0.0
    gross = new_sol - sol_in_pool
    return gross * (1 - POOL_FEE)


@dataclass
class TradeEvent:
    mint: str
    trader: str
    tx_type: str  # "buy" or "sell"
    sol_amount: float
    token_amount: float
    time: datetime
    market_cap_sol: float = 0.0


@dataclass
class TokenScore:
    """Score a token from its trade stream. Higher = more attractive."""

    unique_buyers: int = 0
    buy_count: int = 0
    sell_count: int = 0
    net_sol_flow: float = 0.0
    buy_ratio: float = 0.0  # buy_count / (buy_count + sell_count)
    score: float = 0.0

    @classmethod
    def from_events(
        cls, events: Iterable[TradeEvent], window_seconds: int = 60
    ) -> TokenScore:
        """Score from a stream of trade events within the first `window_seconds`."""
        events = list(events)
        if not events:
            return cls()
        start = events[0].time
        cutoff = start + timedelta(seconds=window_seconds)
        recent = [e for e in events if e.time <= cutoff]
        buyers = {e.trader for e in recent if e.tx_type == "buy"}
        buys = [e for e in recent if e.tx_type == "buy"]
        sells = [e for e in recent if e.tx_type == "sell"]
        net_flow = sum(e.sol_amount for e in buys) - sum(e.sol_amount for e in sells)
        total = len(buys) + len(sells)
        buy_ratio = len(buys) / total if total > 0 else 0.0
        sc = cls(
            unique_buyers=len(buyers),
            buy_count=len(buys),
            sell_count=len(sells),
            net_sol_flow=net_flow,
            buy_ratio=buy_ratio,
        )
        # Simple composite score: more buyers, positive flow, high buy ratio.
        sc.score = (
            sc.unique_buyers * 2.0
            + sc.net_sol_flow * 10.0
            + sc.buy_ratio * 5.0
            - sc.sell_count * 0.5
        )
        return sc


@dataclass
class DevWalletHistory:
    """Track a creator's launch history for rug detection."""

    launches: list[dict] = field(default_factory=list)

    def record(self, mint: str, *, graduated: bool, rug: bool, time: datetime) -> None:
        self.launches.append(
            {"mint": mint, "graduated": graduated, "rug": rug, "time": time}
        )

    @property
    def launch_count(self) -> int:
        return len(self.launches)

    @property
    def rug_count(self) -> int:
        return sum(1 for launch in self.launches if launch["rug"])

    @property
    def grad_count(self) -> int:
        return sum(1 for launch in self.launches if launch["graduated"])

    @property
    def rug_rate(self) -> float:
        if not self.launches:
            return 0.0
        return self.rug_count / len(self.launches)

    def is_serial_deployer(self, window_hours: int = 24, threshold: int = 2) -> bool:
        """True if creator launched >threshold tokens in window_hours."""
        if not self.launches:
            return False
        now = max(launch["time"] for launch in self.launches)
        cutoff = now - timedelta(hours=window_hours)
        recent = [launch for launch in self.launches if launch["time"] >= cutoff]
        return len(recent) > threshold

    def risk_score(self) -> float:
        """Higher = riskier. Serial deployers and high rug rate score high."""
        score = self.rug_rate * 100.0
        if self.is_serial_deployer():
            score += 50.0
        if self.launch_count > MAX_LAUNCHES_FOR_RISK_SCORE:
            score += 10.0
        return score


@dataclass
class ReplayTrade:
    """One simulated trade in a replay."""

    mint: str
    side: str  # "buy" or "sell"
    price: float
    quantity: float
    time: datetime
    fee_sol: float = 0.0
    slippage_sol: float = 0.0


@dataclass
class ReplayEngine:
    """Replay recorded trades and compute PnL with real fees/slippage."""

    trades: list[ReplayTrade] = field(default_factory=list)
    realized_sol: float = 0.0
    _open: dict[str, list[ReplayTrade]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def add_trade(self, trade: ReplayTrade) -> None:
        self.trades.append(trade)
        if trade.side == "buy":
            self._open[trade.mint].append(trade)
        elif trade.side == "sell":
            # FIFO close against open buys.
            open_lots = self._open[trade.mint]
            remaining = trade.quantity
            while remaining > 0 and open_lots:
                lot = open_lots[0]
                take = min(remaining, lot.quantity)
                pnl = (
                    (trade.price - lot.price) * take
                    - trade.fee_sol
                    - trade.slippage_sol
                )
                self.realized_sol += pnl
                lot.quantity -= take
                remaining -= take
                if lot.quantity <= 0:
                    open_lots.pop(0)

    def total_fees(self) -> float:
        return sum(t.fee_sol for t in self.trades)

    def total_slippage(self) -> float:
        return sum(t.slippage_sol for t in self.trades)

    def trade_count(self) -> int:
        return len(self.trades)

    def open_position_count(self) -> int:
        return sum(1 for lots in self._open.values() if lots)

    def summary(self) -> dict:
        return {
            "trades": self.trade_count(),
            "realized_sol": self.realized_sol,
            "total_fees": self.total_fees(),
            "total_slippage": self.total_slippage(),
            "open_positions": self.open_position_count(),
        }
