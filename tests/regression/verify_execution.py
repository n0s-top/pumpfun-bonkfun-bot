"""Offline verifier for execution quality (`src/trading/execution.py`).

No network, no wallet, no funds moved. Covers slippage model, retry budget,
latency tracking, and execution budget.

Run:
    python tests/regression/verify_execution.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.execution import (  # noqa: E402
    ExecutionBudget,
    LatencyTracker,
    retry_allowed,
    slippage_pct,
)

failures = 0


def check(name: str, got, want) -> None:
    global failures
    if isinstance(want, float):
        ok = abs(got - want) < 1e-9
    else:
        ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# 1. Slippage model: zero inputs -> 0.
check("slip: zero pool sol -> 0", slippage_pct(0, 100, 1), 0.0)
check("slip: zero pool tokens -> 0", slippage_pct(10, 0, 1), 0.0)
check("slip: zero trade -> 0", slippage_pct(10, 100, 0), 0.0)
check("slip: negative inputs -> 0", slippage_pct(-1, 100, 1), 0.0)

# 2. Slippage increases with trade size.
s_small = slippage_pct(10.0, 1000.0, 0.1)
s_large = slippage_pct(10.0, 1000.0, 5.0)
check("slip: small > 0", s_small > 0, True)
check("slip: large > small", s_large > s_small, True)

# 3. Slippage is bounded-ish (large trade approaches 100%).
s_huge = slippage_pct(10.0, 1000.0, 100.0)
check("slip: huge trade high impact", s_huge > 0.5, True)

# 4. Slippage decreases with deeper pool.
s_deep = slippage_pct(100.0, 10000.0, 1.0)
s_shallow = slippage_pct(10.0, 1000.0, 1.0)
check("slip: deeper pool lower impact", s_deep < s_shallow, True)

# 5. Fee rate affects slippage.
s_fee = slippage_pct(10.0, 1000.0, 1.0, fee_rate=0.02)
s_nofee = slippage_pct(10.0, 1000.0, 1.0, fee_rate=0.0)
check("slip: higher fee -> higher impact", s_fee > s_nofee, True)

# 6. retry_allowed.
check("retry: attempt 0 < 3 allowed", retry_allowed(0, 3, 0, 30), True)
check("retry: attempt 2 < 3 allowed", retry_allowed(2, 3, 0, 30), True)
check("retry: attempt 3 not allowed", retry_allowed(3, 3, 0, 30), False)
check("retry: attempt 5 not allowed", retry_allowed(5, 3, 0, 30), False)
check("retry: max_attempts 0 -> no", retry_allowed(0, 0, 0, 30), False)
check("retry: elapsed past budget -> no", retry_allowed(0, 3, 30, 30), False)
check("retry: elapsed under budget -> yes", retry_allowed(0, 3, 29, 30), True)
check("retry: max_seconds 0 -> no time limit", retry_allowed(0, 3, 1000, 0), True)

# 7. LatencyTracker.
clock = [0.0]
def fake_clock():
    return clock[0]

lt = LatencyTracker(_clock=fake_clock)
check("latency: no marks -> None", lt.latency_ms(), None)
lt.mark_detect()
clock[0] = 0.15
lt.mark_fill()
check("latency: 150ms", lt.latency_ms(), 150.0)
lt.reset()
check("latency: after reset -> None", lt.latency_ms(), None)
lt.mark_fill()
check("latency: only fill -> None", lt.latency_ms(), None)

# 8. ExecutionBudget.
clock2 = [0.0]
def fake_clock2():
    return clock2[0]

budget = ExecutionBudget(max_attempts=3, max_seconds=10, _clock=fake_clock2)
check("budget: not started, consume 1 -> True", budget.consume(), True)
check("budget: attempts_used 1", budget.attempts_used, 1)
clock2[0] = 5.0
check("budget: consume 2 -> True", budget.consume(), True)
check("budget: attempts_used 2", budget.attempts_used, 2)
clock2[0] = 10.0
check("budget: elapsed >= 10 -> False", budget.consume(), False)
check("budget: attempts_used still 2", budget.attempts_used, 2)
# new budget, exhaust attempts
budget2 = ExecutionBudget(max_attempts=2, max_seconds=100, _clock=fake_clock2)
clock2[0] = 0.0
budget2.start()
check("budget2: consume 1", budget2.consume(), True)
check("budget2: consume 2", budget2.consume(), True)
check("budget2: consume 3 -> False", budget2.consume(), False)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")