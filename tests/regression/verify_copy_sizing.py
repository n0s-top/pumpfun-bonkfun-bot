"""Offline verifier for the pure copy-buy sizing gates (`src/trading/copy_sizing.py`).

No network, no wallet, no funds moved. Covers the balance floor, the deployable
balance, the constant-product impact cap and the dust floor, plus the impact
math the cap is built on.

Run:
    python tests/regression/verify_copy_sizing.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.copy_sizing import balance_floor, plan_copy_buy  # noqa: E402
from trading.execution import max_size_for_impact, slippage_pct  # noqa: E402

failures = 0


def check(name: str, got, want) -> None:
    global failures
    ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


def close(name: str, got: float, want: float, tol: float = 1e-9) -> None:
    global failures
    ok = abs(got - want) <= tol
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# 1. The wallet floor is the larger of the two configured limits.
check("floor: none configured", balance_floor(
    initial_equity_sol=None, max_balance_usage_pct=None, min_wallet_balance=None
), 0.0)
check("floor: 50% of 2 SOL leaves 1 SOL", balance_floor(
    initial_equity_sol=2.0, max_balance_usage_pct=0.5, min_wallet_balance=None
), 1.0)
check("floor: explicit minimum wins", balance_floor(
    initial_equity_sol=2.0, max_balance_usage_pct=0.5, min_wallet_balance=1.5
), 1.5)
check("floor: invalid usage pct ignored", balance_floor(
    initial_equity_sol=2.0, max_balance_usage_pct=1.5, min_wallet_balance=None
), 0.0)

BASE = dict(
    equity_sol=1.0,
    initial_equity_sol=1.0,
    base_amount_sol=0.05,
    max_balance_usage_pct=0.5,
    min_wallet_balance=None,
    min_amount_sol=0.005,
)

# 2. A normal buy takes the configured amount and reports its impact.
plan = plan_copy_buy(**BASE, max_impact_pct=0.05, pool_sol=30.0, pool_tokens=1e9)
check("plan: allowed at a deep pool", plan.allowed, True)
close("plan: spends the base amount", plan.amount_sol, 0.05)
check("plan: impact is positive", plan.impact_pct > 0, True)
check("plan: impact under the cap", plan.impact_pct <= 0.05, True)

# 3. The deployable balance caps the spend, and a depleted wallet is refused.
plan = plan_copy_buy(**{**BASE, "equity_sol": 0.52}, max_impact_pct=None)
close("plan: spend capped by deployable balance", plan.amount_sol, 0.02)
plan = plan_copy_buy(**{**BASE, "equity_sol": 0.5}, max_impact_pct=None)
check("plan: at the floor is refused", plan.allowed, False)
check("plan: at the floor says why", "floor" in (plan.block_reason or ""), True)

# 4. A thin pool cuts the size to the largest buy under the impact cap.
plan = plan_copy_buy(
    **BASE, max_impact_pct=0.05, pool_sol=1.0, pool_tokens=1e9
)
check("plan: thin pool still allowed", plan.allowed, True)
check("plan: thin pool is cut below base", plan.amount_sol < 0.05, True)
check("plan: thin pool impact at the cap", plan.impact_pct <= 0.05 + 1e-9, True)

# 5. A pool too thin for even the minimum size refuses the copy.
plan = plan_copy_buy(
    **{**BASE, "base_amount_sol": 1.0},
    max_impact_pct=1e-6,
    pool_sol=3.0,
    pool_tokens=1e9,
)
check("plan: dust after the cap is refused", plan.allowed, False)
check("plan: dust reason names the minimum", "minimum" in (plan.block_reason or ""), True)

# 6. An unreadable equity is not a zero-spend buy.
plan = plan_copy_buy(**{**BASE, "equity_sol": 0.0}, max_impact_pct=None)
check("plan: zero equity refused", plan.allowed, False)

# 7. The impact cap's size is exact at the boundary, and safe on bad input.
pool_sol, pool_tokens, cap = 10.0, 1e9, 0.05
size = max_size_for_impact(pool_sol, pool_tokens, cap)
check("impact: size is positive", size > 0, True)
check("impact: size impact at or under cap", slippage_pct(pool_sol, pool_tokens, size) <= cap, True)
check(
    "impact: a slightly larger size breaks the cap",
    slippage_pct(pool_sol, pool_tokens, size * 1.01) > cap,
    True,
)
check("impact: unusable pool -> 0", max_size_for_impact(0.0, 1e9, cap), 0.0)
check("impact: no cap -> 0", max_size_for_impact(10.0, 1e9, 0.0), 0.0)
check("impact: cap over 100% -> 0", max_size_for_impact(10.0, 1e9, 1.5), 0.0)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
