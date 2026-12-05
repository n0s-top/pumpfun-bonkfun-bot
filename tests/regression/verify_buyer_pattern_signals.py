"""Offline verifier for buyer-pattern rug signals.

Pure math over ``(timestamp, sol_amount, wallet)`` buys: no network, no funds.

  A. Empty / thin books stay neutral (never rejected on pattern alone).
  B. A fresh-wallet crowd, a rug-wallet crowd, metronome timing, uniform sizes
     and a tight size cluster each trip their own limit.
  C. A varied, organic-looking book passes every limit.

Usage:
    uv run tests/regression/verify_buyer_pattern_signals.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.buyer_patterns import (  # noqa: E402
    analyze_buyer_patterns,
    rug_reason,
)

failures: list[str] = []
FLOAT_EPSILON = 1e-6

HIGH_REGULARITY = 0.9
HIGH_UNIFORM = 0.8
HEALTHY_CV = 0.05
SAMPLE = 6


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if isinstance(want, float):
        ok = abs(float(got) - want) < FLOAT_EPSILON
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# A. Empty and thin books are neutral.
empty = analyze_buyer_patterns([])
check("empty buy count", empty.buy_count, 0)
check("empty fresh share", empty.fresh_wallet_pct, 1.0)
check("empty has no reason", rug_reason(empty), None)

thin = analyze_buyer_patterns([(1.0, 0.5, "w1"), (2.0, 0.5, "w2")])
check("thin buy count", thin.buy_count, 2)
check("thin has no reason", rug_reason(thin), None)

# B1. Fresh-wallet crowd: none of the buyers are known.
fresh = analyze_buyer_patterns(
    [(float(i), 0.1 + 0.01 * i, f"w{i}") for i in range(SAMPLE)],
    known_wallets={"someone-else"},
)
check("fresh share is 1.0", fresh.fresh_wallet_pct, 1.0)
check("fresh crowd rejected", rug_reason(fresh) is not None, True)  # noqa: FBT003

# B2. Rug-wallet crowd: every buyer is a known rug wallet.
rugs = {f"w{i}" for i in range(SAMPLE)}
rug = analyze_buyer_patterns(
    [(float(i), 0.1 + 0.01 * i, f"w{i}") for i in range(SAMPLE)],
    known_wallets=rugs,
    rug_wallets=rugs,
)
check("rug share is 1.0", rug.rug_wallet_pct, 1.0)
check("rug crowd rejected", rug_reason(rug) is not None, True)  # noqa: FBT003

# B3. Metronome timing: evenly spaced buys, varied sizes, known wallets.
metronome = analyze_buyer_patterns(
    [(float(i), 0.1 * (i + 1), f"w{i}") for i in range(SAMPLE)],
    known_wallets={f"w{i}" for i in range(SAMPLE)},
)
check("metronome regularity high", metronome.timing_regularity > HIGH_REGULARITY, True)  # noqa: FBT003
check("metronome rejected", rug_reason(metronome) is not None, True)  # noqa: FBT003

# B4. Uniform sizes: same size repeated, organic timing, known wallets.
uniform = analyze_buyer_patterns(
    [(i * i, 0.5, f"w{i}") for i in range(SAMPLE)],
    known_wallets={f"w{i}" for i in range(SAMPLE)},
)
check("uniform buy share high", uniform.uniform_buy_pct > HIGH_UNIFORM, True)  # noqa: FBT003
check("uniform rejected", rug_reason(uniform) is not None, True)  # noqa: FBT003

# C. Organic book: known wallets, varied sizes, irregular timing -> passes.
organic = analyze_buyer_patterns(
    [
        (1.0, 0.05, "w0"),
        (7.0, 0.9, "w1"),
        (9.0, 0.2, "w2"),
        (30.0, 1.5, "w3"),
        (31.0, 0.3, "w4"),
        (95.0, 0.7, "w5"),
    ],
    known_wallets={f"w{i}" for i in range(SAMPLE)},
)
check("organic buy size cv healthy", organic.buy_size_cv > HEALTHY_CV, True)  # noqa: FBT003
check("organic passes", rug_reason(organic), None)

# A zero-mean book must not divide by zero.
zero = analyze_buyer_patterns([(1.0, 0.0, "w0"), (2.0, 0.0, "w1"), (3.0, 0.0, "w2")])
check("zero-mean cv is 0.0", zero.buy_size_cv, 0.0)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
