"""Offline verifier for the order-flow-aware exit decision.

Pure decision over a flow snapshot: no network, no funds.

  A. Whale dump fires at any age when a sell is a big share of the curve.
  B. Below the hold window the soft exits stay quiet.
  C. Past the hold window, no buying or negative flow while not in profit dumps.
  D. A profitable coin with positive flow holds; a zero-depth curve skips the
     whale-dump share test.

Usage:
    uv run tests/regression/verify_flow_exit.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.flow_exit import (  # noqa: E402
    HOLD,
    SELL_ALL,
    FlowExitLimits,
    FlowSnapshot,
    evaluate,
)

failures: list[str] = []


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# A. Whale dump: 12 SOL sell on a 100 SOL curve = 12% >= 10%.
dump = FlowSnapshot(
    net_flow_sol=-11.0,
    largest_sell_sol=12.0,
    curve_sol=100.0,
    buy_count=5,
    unique_buyers=5,
)
check(
    "whale dump fires young",
    evaluate(dump, multiplier=1.0, elapsed_s=1.0).action,
    SELL_ALL,
)
check(
    "whale dump sells all",
    evaluate(dump, multiplier=1.0, elapsed_s=1.0).sell_pct,
    100.0,
)

# B. Young coin, no dump, zero buys -> still holds before the hold window.
quiet = FlowSnapshot(
    net_flow_sol=0.0,
    largest_sell_sol=1.0,
    curve_sol=100.0,
    buy_count=0,
    unique_buyers=0,
)
check("young holds", evaluate(quiet, multiplier=1.0, elapsed_s=10.0).action, HOLD)

# C. Past the hold window: no buying dumps.
check(
    "momentum death dumps",
    evaluate(quiet, multiplier=1.0, elapsed_s=120.0).action,
    SELL_ALL,
)

# C2. Past the hold window, negative flow while not in profit dumps.
weak = FlowSnapshot(
    net_flow_sol=-5.0,
    largest_sell_sol=1.0,
    curve_sol=100.0,
    buy_count=3,
    unique_buyers=3,
)
check(
    "flow exhaustion dumps",
    evaluate(weak, multiplier=1.0, elapsed_s=120.0).action,
    SELL_ALL,
)

# D. Profitable coin with positive flow holds.
healthy = FlowSnapshot(
    net_flow_sol=8.0,
    largest_sell_sol=1.0,
    curve_sol=100.0,
    buy_count=9,
    unique_buyers=7,
)
check(
    "profitable holds",
    evaluate(healthy, multiplier=1.5, elapsed_s=300.0).action,
    HOLD,
)

# D2. Zero-depth curve skips the whale-dump share test.
nodepth = FlowSnapshot(
    net_flow_sol=1.0, largest_sell_sol=50.0, curve_sol=0.0, buy_count=4, unique_buyers=4
)
check(
    "zero depth skips whale test",
    evaluate(nodepth, multiplier=1.2, elapsed_s=120.0).action,
    HOLD,
)

# Custom limits move the hold gate and the dump share.
custom = FlowExitLimits(min_hold_seconds=5.0, max_large_sell_curve_pct=50.0)
check(
    "custom hold gate",
    evaluate(quiet, multiplier=1.0, elapsed_s=6.0, limits=custom).action,
    SELL_ALL,
)
check(
    "custom dump share",
    evaluate(dump, multiplier=1.0, elapsed_s=1.0, limits=custom).action,
    HOLD,
)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
