"""Offline verifier for the standard technical indicators.

Pure math over price/volume series: no network, no funds.

  A. SMA / EMA / Wilder smoothing match hand-computed series.
  B. RSI is 100 for pure gains, 50 for a flat series, None when too short.
  C. VWAP weights the typical price by volume and refuses bad input.
  D. Bollinger, volume spike, price change and drawdown match hand values and
     return None on short or non-positive input.

Usage:
    uv run tests/regression/verify_indicators.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.indicators import (  # noqa: E402
    bollinger,
    drawdown_from_peak,
    ema,
    price_change_pct,
    rsi,
    sma,
    volume_spike,
    vwap,
    wilder_smooth,
)

failures: list[str] = []
FLOAT_EPSILON = 1e-9


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if isinstance(want, float):
        ok = abs(float(got) - want) < FLOAT_EPSILON
    if isinstance(want, list) and want and isinstance(want[0], float):
        ok = len(got) == len(want) and all(
            abs(g - w) < FLOAT_EPSILON for g, w in zip(got, want, strict=True)
        )
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# A. Averages.
check("sma", sma([1, 2, 3, 4], 2), [1.5, 2.5, 3.5])
check("ema", ema([1, 2, 3, 4], 2), [1.5, 2.5, 3.5])
check("wilder", wilder_smooth([1, 2, 3, 4], 2), 3.125)
check("sma short", sma([1], 2), [])
check("ema short", ema([1], 2), [])

# B. RSI.
check("rsi pure gains", rsi([1, 2, 3, 4], 2), 100.0)
check("rsi flat", rsi([5, 5, 5, 5], 2), 50.0)
check("rsi short", rsi([1, 2], 2), None)

# C. VWAP.
check("vwap", vwap([2, 2], [0, 0], [1, 1], [1, 1]), 1.0)
check("vwap mismatch", vwap([2], [0, 0], [1, 1], [1, 1]), None)
check("vwap zero volume", vwap([1], [0], [1], [0]), None)

# D. Bollinger, spike, change, drawdown.
check("bollinger", bollinger([1, 2, 3], 2), (1.5, 2.5, 3.5))
check("bollinger short", bollinger([1], 2), None)
check("volume spike", volume_spike([1, 1, 1, 3], 2), 3.0)
check("volume spike zero mean", volume_spike([0, 0, 1], 2), None)
check("price change", price_change_pct([10, 11, 12], 1), (12 - 11) / 11)
check("price change short", price_change_pct([1, 2], 5), None)
check("drawdown", drawdown_from_peak(10, 7), 0.3)
check("drawdown zero peak", drawdown_from_peak(0, 7), None)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
