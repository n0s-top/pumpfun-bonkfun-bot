"""One pre-buy risk gate shared by every strategy.

Both the universal sniper and the smart-money copy trader used to inline their
own copy of the kill-switch check, and the two copies drifted (one passed
unrealized PnL and open exposure, the other did not). `pre_buy_gate` is the
single path: it reads the engine's daily realized PnL, applies every account-wide
kill switch, and caps the spend to the equity percentage. Pure aside from the
engine's own state file, so a verifier can drive it without a wallet or RPC.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from trading.risk_engine import RiskEngine


def pre_buy_gate(
    risk_engine: RiskEngine,
    *,
    equity_sol: float,
    base_amount_sol: float,
    unrealized_sol: float = 0.0,
    open_exposure_sol: float = 0.0,
) -> tuple[str | None, float]:
    """Return ``(block_reason, capped_amount_sol)`` for one buy.

    ``block_reason`` is None when the buy may proceed; ``capped_amount_sol`` is
    the spend after the equity-percentage cap (equal to ``base_amount_sol`` when
    blocked, so a caller that ignores the reason still cannot overspend).
    """
    block = risk_engine.block_reason(
        risk_engine.daily_realized_sol,
        equity_sol,
        unrealized_sol,
        open_exposure_sol,
    )
    if block is not None:
        return block, base_amount_sol
    return None, risk_engine.size_cap_sol(equity_sol, base_amount_sol)
