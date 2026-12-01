"""Hedge-fund style risk engine: kill switches and equity-capped sizing.

Pure where possible: `RiskEngine.block_reason` and `size_cap_sol` take numbers
and return decisions, so they can be verified offline without a wallet or RPC.

Usage in the trader: read the wallet SOL balance as equity, ask
`block_reason(realized_sol, equity_sol)` before each buy; if blocked, skip the
coin. Otherwise pass `size_cap_sol(equity_sol, buy_amount)` as the spend cap
to the buyer.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RiskEngine:
    """Session-level risk controls.

    All amounts in SOL. `peak_equity_sol` is the high-water mark used for
    drawdown; `realized_sol` is session realized PnL (wins positive, losses
    negative). Both are updated by the trader on each position close.
    """

    max_daily_loss_sol: float | None = None
    max_drawdown_sol: float | None = None
    position_size_equity_pct: float | None = None

    peak_equity_sol: float | None = None
    realized_sol: float = 0.0

    def update_peak(self, equity_sol: float) -> None:
        """Raise the high-water mark; call after every balance read."""
        if self.peak_equity_sol is None or equity_sol > self.peak_equity_sol:
            self.peak_equity_sol = equity_sol

    def add_realized(self, pnl_sol: float) -> None:
        """Add realized PnL from a closed position; call on every exit."""
        self.realized_sol += pnl_sol

    def block_reason(self, realized_sol: float, equity_sol: float) -> str | None:
        """Why no new buys may be opened, or None.

        `realized_sol` and `equity_sol` are the live values; the engine keeps
        its own `realized_sol`/`peak_equity_sol` but this method takes the
        caller's current readings so a single engine instance can be reused
        across sessions in tests.
        """
        if self.max_daily_loss_sol is not None and realized_sol <= -abs(
            self.max_daily_loss_sol
        ):
            return f"daily loss limit {self.max_daily_loss_sol} SOL reached ({realized_sol:.6f} SOL)"
        self.update_peak(equity_sol)
        if (
            self.max_drawdown_sol is not None
            and self.peak_equity_sol is not None
            and self.peak_equity_sol - equity_sol >= abs(self.max_drawdown_sol)
        ):
            return f"drawdown limit {self.max_drawdown_sol} SOL reached (peak {self.peak_equity_sol:.6f}, now {equity_sol:.6f})"
        return None

    def size_cap_sol(self, equity_sol: float, buy_amount: float) -> float:
        """Cap a buy amount to `position_size_equity_pct` of equity, if set."""
        if self.position_size_equity_pct is None:
            return buy_amount
        pct = self.position_size_equity_pct
        if not 0 < pct <= 1:
            return buy_amount
        cap = equity_sol * pct
        return min(buy_amount, cap)
