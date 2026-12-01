"""Offline verifier for the hedge-fund risk engine (`src/trading/risk_engine.py`).

No network, no wallet, no funds moved. Covers every kill switch and the equity
cap, including the drawdown high-water mark and the daily-loss floor.

Run:
    python tests/regression/verify_risk_engine.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.risk_engine import RiskEngine  # noqa: E402

failures = 0


def check(name: str, got, want) -> None:
    global failures
    ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# 1. No limits set -> never blocked.
engine = RiskEngine()
check("no limits: never blocked", engine.block_reason(0.0, 10.0), None)
check(
    "no limits: size unchanged",
    engine.size_cap_sol(10.0, 0.0001),
    0.0001,
)

# 2. Daily loss limit blocks once reached (equity irrelevant).
engine = RiskEngine(max_daily_loss_sol=0.5)
check("daily loss: below limit not blocked", engine.block_reason(-0.4, 10.0), None)
check(
    "daily loss: at limit blocked",
    engine.block_reason(-0.5, 10.0),
    "daily loss limit 0.5 SOL reached (-0.500000 SOL)",
)
check(
    "daily loss: past limit blocked",
    engine.block_reason(-0.9, 10.0),
    "daily loss limit 0.5 SOL reached (-0.900000 SOL)",
)

# 3. Drawdown uses the high-water mark; a fresh peak does not block.
engine = RiskEngine(max_drawdown_sol=1.0)
check(
    "drawdown: new peak updates, not blocked",
    engine.block_reason(0.0, 10.0),
    None,
)
check("drawdown: peak now 10.0", engine.peak_equity_sol, 10.0)
check(
    "drawdown: -0.5 SOL drop not blocked",
    engine.block_reason(0.0, 9.5),
    None,
)
check(
    "drawdown: -1.0 SOL drop blocked",
    engine.block_reason(0.0, 9.0),
    "drawdown limit 1.0 SOL reached (peak 10.000000, now 9.000000)",
)
check("drawdown: peak still 10.0", engine.peak_equity_sol, 10.0)
# A new peak raises the water mark; the same absolute equity no longer blocks.
check(
    "drawdown: new peak 12.0 clears block",
    engine.block_reason(0.0, 12.0),
    None,
)
check("drawdown: peak now 12.0", engine.peak_equity_sol, 12.0)
check(
    "drawdown: -1.0 from new peak blocked",
    engine.block_reason(0.0, 11.0),
    "drawdown limit 1.0 SOL reached (peak 12.000000, now 11.000000)",
)

# 4. Equity cap scales the buy amount; None cap leaves it alone.
engine = RiskEngine(position_size_equity_pct=0.1)
check("cap: 10% of 10 SOL = 1.0 SOL", engine.size_cap_sol(10.0, 0.0001), 0.0001)
check(
    "cap: 10% of 10 SOL vs 2.0 SOL buy -> 1.0 SOL",
    engine.size_cap_sol(10.0, 2.0),
    1.0,
)
check("cap: small equity shrinks buy", engine.size_cap_sol(0.005, 0.01), 0.0005)
engine = RiskEngine()
check("cap: no pct -> unchanged", engine.size_cap_sol(10.0, 0.0001), 0.0001)

# 5. Invalid pct (<=0 or >1) is ignored, no crash.
engine = RiskEngine(position_size_equity_pct=0.0)
check("cap: pct 0 ignored", engine.size_cap_sol(10.0, 0.0001), 0.0001)
engine = RiskEngine(position_size_equity_pct=1.5)
check("cap: pct 1.5 ignored", engine.size_cap_sol(10.0, 0.0001), 0.0001)

# 6. Realized PnL feeds the daily-loss check.
engine = RiskEngine(max_daily_loss_sol=0.5, position_size_equity_pct=None)
engine.add_realized(-0.3)
check(
    "realized: -0.3 not blocked",
    engine.block_reason(-0.3, 10.0),
    None,
)
engine.add_realized(-0.3)  # total -0.6
check(
    "realized: -0.6 blocked",
    engine.block_reason(-0.6, 10.0),
    "daily loss limit 0.5 SOL reached (-0.600000 SOL)",
)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
