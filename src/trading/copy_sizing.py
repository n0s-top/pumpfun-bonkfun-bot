"""Pure sizing and gates for one smart-money copy buy.

`RiskEngine` answers the kill switches; this module turns its answer and the
wallet's deployable balance into the amount actually sent, and refuses a size
whose constant-product impact would eat the edge. Every function is pure so a
verifier can exercise the gates without a wallet, RPC or the bot.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from trading.execution import max_size_for_impact, slippage_pct


@dataclass(frozen=True)
class BuyPlan:
    """The amount to spend and what the gates said about it."""

    amount_sol: float
    impact_pct: float
    floor_sol: float
    block_reason: str | None = None

    @property
    def allowed(self) -> bool:
        return self.block_reason is None and self.amount_sol > 0


def balance_floor(
    *,
    initial_equity_sol: float | None,
    max_balance_usage_pct: float | None,
    min_wallet_balance: float | None,
) -> float:
    """SOL that must stay in the wallet, the larger of both configured floors.

    `max_balance_usage_pct` is the share that may be deployed, so its floor is
    the rest of the initial balance. A fraction outside (0, 1] is ignored, as
    in `RiskEngine`.
    """
    floors: list[float] = []
    if (
        initial_equity_sol is not None
        and max_balance_usage_pct is not None
        and 0 < max_balance_usage_pct <= 1
    ):
        floors.append(initial_equity_sol * (1.0 - max_balance_usage_pct))
    if min_wallet_balance is not None and min_wallet_balance > 0:
        floors.append(min_wallet_balance)
    return max(floors, default=0.0)


def plan_copy_buy(  # noqa: PLR0913 - one pure decision per gate
    *,
    equity_sol: float,
    initial_equity_sol: float | None,
    base_amount_sol: float,
    max_balance_usage_pct: float | None = None,
    min_wallet_balance: float | None = None,
    min_amount_sol: float = 0.005,
    max_impact_pct: float | None = None,
    pool_sol: float | None = None,
    pool_tokens: float | None = None,
    fee_rate: float = 0.0125,
) -> BuyPlan:
    """Spend `base_amount_sol` if the balance and curve allow it.

    The amount is capped by the deployable balance and by the largest buy whose
    modeled impact stays under `max_impact_pct`. A plan below `min_amount_sol`
    is refused rather than sent as dust.
    """
    floor = balance_floor(
        initial_equity_sol=initial_equity_sol,
        max_balance_usage_pct=max_balance_usage_pct,
        min_wallet_balance=min_wallet_balance,
    )
    if not math.isfinite(equity_sol) or equity_sol <= 0:
        return BuyPlan(0.0, 0.0, floor, "wallet balance is unreadable or zero")
    available = equity_sol - floor
    if available <= 0:
        return BuyPlan(
            0.0,
            0.0,
            floor,
            f"wallet holds {equity_sol:.6f} SOL, at or below the "
            f"{floor:.6f} SOL floor",
        )
    amount = min(base_amount_sol, available)
    impact = 0.0
    if (
        max_impact_pct is not None
        and pool_sol is not None
        and pool_sol > 0
        and pool_tokens is not None
        and pool_tokens > 0
    ):
        cap = max_size_for_impact(
            pool_sol, pool_tokens, max_impact_pct, fee_rate=fee_rate
        )
        amount = min(amount, cap)
        impact = slippage_pct(pool_sol, pool_tokens, amount, fee_rate=fee_rate)
    if amount < min_amount_sol:
        return BuyPlan(
            amount,
            impact,
            floor,
            f"size {amount:.6f} SOL is below the {min_amount_sol:g} SOL minimum",
        )
    return BuyPlan(amount, impact, floor)
