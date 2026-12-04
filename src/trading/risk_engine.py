"""Risk engine for daily loss, account-wide drawdown and per-buy sizing.

`block_reason` and `size_cap_sol` make decisions without a wallet or RPC. Read
the wallet SOL balance and the open positions' unrealized PnL before each buy;
with `state_file`, the UTC-day loss and NAV high-water mark persist across
restarts.

Drawdown is measured on **account NAV** (liquid wallet SOL plus unrealized PnL
on open positions), not on liquid SOL alone, so an open losing position counts
against the limit before it is sold. `max_unrealized_loss_sol` and
`max_portfolio_heat_sol` add a mark-to-market loss floor and a cap on total
capital deployed across open positions.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


@dataclass
class RiskEngine:
    """UTC-day and account-wide risk controls.

    All amounts are SOL. `peak_equity_sol` tracks account NAV high-water mark
    (liquid wallet SOL plus unrealized PnL), not liquid SOL alone. A corrupt or
    unwritable state file blocks new buys.
    """

    max_daily_loss_sol: float | None = None
    max_drawdown_sol: float | None = None
    position_size_equity_pct: float | None = None
    # Mark-to-market floor: block new buys once open positions' unrealized PnL
    # falls this far below zero (SOL). None: off.
    max_unrealized_loss_sol: float | None = None
    # Cap on total capital deployed across open positions (SOL). None: off.
    max_portfolio_heat_sol: float | None = None
    state_file: str | None = None

    peak_equity_sol: float | None = None
    realized_sol: float = 0.0
    _state_day: str = field(default="", init=False, repr=False)
    _state_error: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        """Restore the UTC-day loss and balance high-water marks, if present."""
        self._state_day = self._today()
        if not self.state_file:
            return
        try:
            raw = json.loads(Path(self.state_file).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            self._state_error = f"risk state cannot be read: {error}"
            return
        if not isinstance(raw, dict) or raw.get("day") != self._state_day:
            return
        realized = raw.get("realized_sol", 0.0)
        peak = raw.get("peak_balance_sol")
        if (
            isinstance(realized, bool)
            or not isinstance(realized, (int, float))
            or not math.isfinite(realized)
            or (
                peak is not None
                and (
                    isinstance(peak, bool)
                    or not isinstance(peak, (int, float))
                    or not math.isfinite(peak)
                    or peak < 0
                )
            )
        ):
            self._state_error = "risk state contains invalid values"
            return
        self.realized_sol = float(realized)
        self.peak_equity_sol = float(peak) if peak is not None else None

    @staticmethod
    def _today() -> str:
        return datetime.now(UTC).date().isoformat()

    def _roll_day(self) -> None:
        day = self._today()
        if day != self._state_day:
            self._state_day = day
            self.realized_sol = 0.0
            self.peak_equity_sol = None
            self._persist()

    def _persist(self) -> None:
        if not self.state_file or self._state_error:
            return
        path = Path(self.state_file)
        temporary = path.with_suffix(path.suffix + ".tmp")
        payload = {
            "day": self._state_day,
            "realized_sol": self.realized_sol,
            "peak_balance_sol": self.peak_equity_sol,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(payload) + "\n", encoding="utf-8")
            temporary.replace(path)
        except OSError as error:
            self._state_error = f"risk state cannot be saved: {error}"

    @property
    def daily_realized_sol(self) -> float:
        """Realized PnL for the current UTC day, resetting at day rollover."""
        self._roll_day()
        return self.realized_sol

    def update_peak(self, equity_sol: float) -> None:
        """Raise the UTC-day SOL-balance high-water mark."""
        self._roll_day()
        if not math.isfinite(equity_sol) or equity_sol < 0:
            return
        if self.peak_equity_sol is None or equity_sol > self.peak_equity_sol:
            self.peak_equity_sol = equity_sol
            self._persist()

    def add_realized(self, pnl_sol: float) -> None:
        """Add closed-trade PnL to the persisted UTC-day loss total."""
        self._roll_day()
        if not math.isfinite(pnl_sol):
            self._state_error = "risk state received non-finite realized PnL"
            return
        self.realized_sol += pnl_sol
        self._persist()

    def account_nav(self, equity_sol: float, unrealized_sol: float = 0.0) -> float:
        """Mark-to-market account value: liquid SOL plus unrealized PnL."""
        nav = equity_sol + unrealized_sol
        return nav if math.isfinite(nav) else equity_sol

    def block_reason(
        self,
        realized_sol: float,
        equity_sol: float,
        unrealized_sol: float = 0.0,
        open_exposure_sol: float = 0.0,
    ) -> str | None:
        """Why no new buys may be opened, or None.

        `realized_sol`, `equity_sol`, `unrealized_sol` and `open_exposure_sol`
        are the live values; the engine keeps its own `realized_sol`/
        `peak_equity_sol` but this method takes the caller's current readings so
        a single engine instance can be reused across sessions in tests.

        Drawdown is measured against account NAV (`equity_sol` plus
        `unrealized_sol`), so an open losing position counts before it is sold.
        `unrealized_sol` and `open_exposure_sol` default to 0, which reproduces
        the liquid-only behaviour.
        """
        self._roll_day()
        if self._state_error:
            return self._state_error
        loss_value = self.daily_realized_sol if self.state_file else realized_sol
        if self.max_daily_loss_sol is not None and loss_value <= -abs(
            self.max_daily_loss_sol
        ):
            return f"daily loss limit {self.max_daily_loss_sol} SOL reached ({loss_value:.6f} SOL)"
        if (
            self.max_unrealized_loss_sol is not None
            and unrealized_sol <= -abs(self.max_unrealized_loss_sol)
        ):
            return (
                f"unrealized loss limit {self.max_unrealized_loss_sol} SOL reached "
                f"({unrealized_sol:.6f} SOL)"
            )
        if (
            self.max_portfolio_heat_sol is not None
            and open_exposure_sol >= abs(self.max_portfolio_heat_sol)
        ):
            return (
                f"portfolio heat limit {self.max_portfolio_heat_sol} SOL reached "
                f"({open_exposure_sol:.6f} SOL deployed)"
            )
        nav = self.account_nav(equity_sol, unrealized_sol)
        self.update_peak(nav)
        if (
            self.max_drawdown_sol is not None
            and self.peak_equity_sol is not None
            and self.peak_equity_sol - nav >= abs(self.max_drawdown_sol)
        ):
            return f"drawdown limit {self.max_drawdown_sol} SOL reached (peak {self.peak_equity_sol:.6f}, now {nav:.6f})"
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
