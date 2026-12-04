"""Offline verifier for account-wide risk (`risk_engine` NAV drawdown,
unrealized-loss and portfolio-heat limits) and the shared `pre_buy_gate`.

No network, no wallet, no funds moved. Reproduces the account-wide behaviour
that the liquid-only engine could not express: an open losing position counts
against drawdown before it is sold, and a mark-to-market floor / deployed-capital
cap blocks new buys.

Run:
    python tests/regression/verify_risk_engine_account.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.risk_engine import RiskEngine  # noqa: E402
from trading.risk_gate import pre_buy_gate  # noqa: E402

failures = 0


def check(name: str, got: object, want: object) -> None:
    global failures  # noqa: PLW0603
    ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# 1. Drawdown is measured on NAV (equity + unrealized), not liquid SOL alone.
engine = RiskEngine(max_drawdown_sol=1.0)
check("nav: fresh peak not blocked", engine.block_reason(0.0, 10.0, 0.0, 0.0), None)
check("nav: peak is 10.0", engine.peak_equity_sol, 10.0)
# Liquid SOL is still 10 but an open position is down 1.0 -> NAV 9.0 -> blocked.
check(
    "nav: unrealized -1.0 blocks at NAV 9.0",
    engine.block_reason(0.0, 10.0, -1.0, 0.0),
    "drawdown limit 1.0 SOL reached (peak 10.000000, now 9.000000)",
)
# A smaller unrealized loss does not block.
engine = RiskEngine(max_drawdown_sol=1.0)
engine.block_reason(0.0, 10.0, 0.0, 0.0)
check(
    "nav: unrealized -0.5 not blocked",
    engine.block_reason(0.0, 10.0, -0.5, 0.0),
    None,
)

# 2. account_nav is equity + unrealized, and falls back to equity when non-finite.
engine = RiskEngine()
check("account_nav: 10 + (-2) = 8", engine.account_nav(10.0, -2.0), 8.0)
check(
    "account_nav: nan unrealized -> equity",
    engine.account_nav(10.0, float("nan")),
    10.0,
)

# 3. Unrealized-loss floor blocks new buys.
engine = RiskEngine(max_unrealized_loss_sol=2.0)
check("unrealized: -1.0 not blocked", engine.block_reason(0.0, 10.0, -1.0, 0.0), None)
check(
    "unrealized: -2.0 blocked",
    engine.block_reason(0.0, 10.0, -2.0, 0.0),
    "unrealized loss limit 2.0 SOL reached (-2.000000 SOL)",
)

# 4. Portfolio-heat cap blocks once deployed capital reaches the limit.
engine = RiskEngine(max_portfolio_heat_sol=5.0)
check("heat: 4.0 deployed not blocked", engine.block_reason(0.0, 10.0, 0.0, 4.0), None)
check(
    "heat: 5.0 deployed blocked",
    engine.block_reason(0.0, 10.0, 0.0, 5.0),
    "portfolio heat limit 5.0 SOL reached (5.000000 SOL deployed)",
)

# 5. pre_buy_gate returns the reason and leaves the amount unchanged when blocked.
engine = RiskEngine(max_daily_loss_sol=0.5)
engine.add_realized(-0.5)
reason, amount = pre_buy_gate(engine, equity_sol=10.0, base_amount_sol=0.02)
check("gate: blocked reason set", reason is not None, True)  # noqa: FBT003
check("gate: blocked amount unchanged", amount, 0.02)

# 6. pre_buy_gate caps the amount by the equity percentage when allowed.
engine = RiskEngine(position_size_equity_pct=0.1)
reason, amount = pre_buy_gate(
    engine,
    equity_sol=10.0,
    base_amount_sol=2.0,
    unrealized_sol=0.0,
    open_exposure_sol=0.0,
)
check("gate: allowed reason None", reason, None)
check("gate: 10% equity cap -> 1.0", amount, 1.0)

# 7. pre_buy_gate forwards unrealized/exposure to the account-wide checks.
engine = RiskEngine(max_unrealized_loss_sol=1.0)
reason, _ = pre_buy_gate(
    engine, equity_sol=10.0, base_amount_sol=0.02, unrealized_sol=-1.0
)
check("gate: forwards unrealized loss", reason is not None, True)  # noqa: FBT003

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
