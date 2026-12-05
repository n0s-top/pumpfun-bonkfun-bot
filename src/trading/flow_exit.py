"""Order-flow-aware exit decision, pure and side-effect free.

Given one flow snapshot and the position's current multiple, decide whether to
hold or dump. It reads no chain, keeps no history and moves no funds: a caller
that already tracks order flow feeds a snapshot in and acts on the decision.
The rules cover the three flow signals a price-only exit cannot see — a whale
dump, buying drying up, and net flow turning negative while the coin is not in
meaningful profit.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass

HOLD = "hold"
SELL_ALL = "sell_all"


@dataclass(frozen=True)
class FlowSnapshot:
    """One tick of order flow for a coin.

    ``net_flow_sol`` is buys minus sells over the window; ``largest_sell_sol`` is
    the biggest single sell; ``curve_sol`` is the curve's SOL depth (0 when
    unknown, which disables the whale-dump share test).
    """

    net_flow_sol: float
    largest_sell_sol: float
    curve_sol: float
    buy_count: int
    unique_buyers: int


@dataclass(frozen=True)
class FlowExitLimits:
    """Thresholds for the flow exit. ``min_hold_seconds`` gates the soft exits.

    The whale-dump share is a percent of curve depth; ``min_buys`` is the buy
    count below which buying is treated as dead (only checked past the hold).
    """

    min_hold_seconds: float = 90.0
    max_large_sell_curve_pct: float = 10.0
    min_buys: int = 1
    exhaustion_net_flow_sol: float = -0.1
    exhaustion_min_mult: float = 1.1


@dataclass(frozen=True)
class FlowDecision:
    """What to do this tick. ``sell_pct`` is 0 for a hold, 100 for a dump."""

    action: str
    reason: str
    sell_pct: float


_HOLD = FlowDecision(HOLD, "flow within limits", 0.0)


def evaluate(
    flow: FlowSnapshot,
    *,
    multiplier: float,
    elapsed_s: float,
    limits: FlowExitLimits | None = None,
) -> FlowDecision:
    """Decide hold vs. dump from one flow snapshot.

    The whale dump fires at any age; the soft exits (no buying, negative flow
    while not in profit) wait ``min_hold_seconds`` so a fresh entry is not sold
    on the lull before it runs.
    """
    lim = limits or FlowExitLimits()

    if flow.curve_sol > 0:
        sell_curve_pct = flow.largest_sell_sol / flow.curve_sol * 100
        if sell_curve_pct >= lim.max_large_sell_curve_pct:
            return FlowDecision(
                SELL_ALL,
                f"whale_dump: {flow.largest_sell_sol:.2f} SOL "
                f"({sell_curve_pct:.1f}% of {flow.curve_sol:.0f} SOL curve)",
                100.0,
            )

    if elapsed_s >= lim.min_hold_seconds:
        if flow.buy_count < lim.min_buys:
            return FlowDecision(
                SELL_ALL,
                f"momentum_death: {flow.buy_count} buys in window",
                100.0,
            )
        if (
            multiplier < lim.exhaustion_min_mult
            and flow.net_flow_sol < lim.exhaustion_net_flow_sol
        ):
            return FlowDecision(
                SELL_ALL,
                f"flow_exhaustion: net {flow.net_flow_sol:.2f} SOL, mult={multiplier:.2f}x",
                100.0,
            )

    return _HOLD


class FlowTracker:
    """Rolling per-mint order flow, fed from decoded trades.

    The trader records every buy/sell it decodes; the position monitor asks for a
    decision each tick. ``window_seconds`` is the trailing window the snapshot
    covers; ``curve_sol`` is the last non-zero curve depth seen for the mint (0
    disables the whale-dump share test). Pure bookkeeping: no chain, no funds.
    """

    def __init__(
        self, window_seconds: float = 60.0, limits: FlowExitLimits | None = None
    ) -> None:
        self.window_seconds = window_seconds
        self.limits = limits or FlowExitLimits()
        self._trades: dict[str, deque[tuple[float, bool, float, str]]] = {}
        self._curve: dict[str, float] = {}

    def record(  # noqa: PLR0913
        self,
        mint: str,
        *,
        is_buy: bool,
        sol_amount: float,
        user: str,
        curve_sol: float = 0.0,
        ts: float | None = None,
    ) -> None:
        """Add one trade to `mint`'s window and drop entries older than it."""
        now = ts if ts is not None else time.time()
        trades = self._trades.setdefault(mint, deque())
        trades.append((now, bool(is_buy), float(sol_amount), user))
        if curve_sol > 0:
            self._curve[mint] = float(curve_sol)
        cutoff = now - self.window_seconds
        while trades and trades[0][0] < cutoff:
            trades.popleft()

    def snapshot(self, mint: str) -> FlowSnapshot:
        """Net flow, largest sell, buy count and unique buyers over the window."""
        trades = self._trades.get(mint)
        curve = self._curve.get(mint, 0.0)
        if not trades:
            return FlowSnapshot(0.0, 0.0, curve, 0, 0)
        cutoff = time.time() - self.window_seconds
        while trades and trades[0][0] < cutoff:
            trades.popleft()
        if not trades:
            self._trades.pop(mint, None)
            return FlowSnapshot(0.0, 0.0, curve, 0, 0)
        net = 0.0
        largest_sell = 0.0
        buys = 0
        buyers: set[str] = set()
        for _ts, is_buy, sol, user in trades:
            if is_buy:
                net += sol
                buys += 1
                buyers.add(user)
            else:
                net -= sol
                largest_sell = max(largest_sell, sol)
        return FlowSnapshot(net, largest_sell, curve, buys, len(buyers))

    def decision(
        self, mint: str, *, multiplier: float, elapsed_s: float
    ) -> FlowDecision:
        """The hold/dump call for `mint` at the current multiple and age."""
        return evaluate(
            self.snapshot(mint),
            multiplier=multiplier,
            elapsed_s=elapsed_s,
            limits=self.limits,
        )

    def discard(self, mint: str) -> None:
        """Forget a mint once its position is gone."""
        self._trades.pop(mint, None)
        self._curve.pop(mint, None)
