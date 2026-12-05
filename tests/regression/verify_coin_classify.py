"""Offline verifier for the speed-based coin fingerprint.

Pure classification over a flow-arrival time: no network, no funds.

  A. ``None`` is UNKNOWN and carries no exit hints.
  B. Each band edge is half-open: 14.9s ROCKET, 15s BUILDER, 30s GRINDER,
     60s SLOW_BURNER.
  C. Each band carries its suggested trail fraction and max-hold window.
  D. Custom limits move the edges and the hints.

Usage:
    uv run tests/regression/verify_coin_classify.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.coin_classify import (  # noqa: E402
    ClassifyLimits,
    CoinType,
    classify,
)

failures: list[str] = []
FLOAT_EPSILON = 1e-6


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if isinstance(want, float):
        ok = abs(float(got) - want) < FLOAT_EPSILON
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# A. Unknown flow time.
unknown = classify(None)
check("none is unknown", unknown.coin_type, CoinType.UNKNOWN)
check("unknown has no trail", unknown.trailing_stop_pct, None)
check("unknown has no hold", unknown.max_hold_seconds, None)

# B. Half-open band edges.
check("14.9s is rocket", classify(14.9).coin_type, CoinType.ROCKET)
check("15s is builder", classify(15.0).coin_type, CoinType.BUILDER)
check("29.9s is builder", classify(29.9).coin_type, CoinType.BUILDER)
check("30s is grinder", classify(30.0).coin_type, CoinType.GRINDER)
check("59.9s is grinder", classify(59.9).coin_type, CoinType.GRINDER)
check("60s is slow burner", classify(60.0).coin_type, CoinType.SLOW_BURNER)

# C. Each band carries its hints.
check("rocket trail", classify(10.0).trailing_stop_pct, 0.08)
check("rocket hold", classify(10.0).max_hold_seconds, 300.0)
check("builder hold", classify(20.0).max_hold_seconds, 240.0)
check("grinder trail", classify(40.0).trailing_stop_pct, 0.07)
check("slow hold", classify(120.0).max_hold_seconds, 180.0)
check("time is kept", classify(42.0).time_to_flow, 42.0)

# D. Custom limits move edges and hints.
custom = ClassifyLimits(
    rocket_seconds=5.0,
    builder_seconds=10.0,
    grinder_seconds=20.0,
    rocket_trail=0.05,
    slow_hold=90.0,
)
check("custom 5s is builder", classify(5.0, custom).coin_type, CoinType.BUILDER)
check("custom 20s is slow", classify(20.0, custom).coin_type, CoinType.SLOW_BURNER)
check("custom rocket trail", classify(1.0, custom).trailing_stop_pct, 0.05)
check("custom slow hold", classify(30.0, custom).max_hold_seconds, 90.0)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
