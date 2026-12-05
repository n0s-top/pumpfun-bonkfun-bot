"""Offline verifier for the opt-in RSI exit wired into Position.

No network, no funds. The RSI exit is off unless configured, so the default
path is unchanged.

  A. A strictly falling series with rsi_exit_below fires ExitReason.RSI.
  B. A strictly rising series with rsi_exit_above fires ExitReason.RSI.
  C. With no RSI config the same series never exits on RSI.
  D. Too few recorded prices cannot fire; record_price ignores non-positive.

Usage:
    uv run tests/regression/verify_indicator_exit.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from solders.pubkey import Pubkey  # noqa: E402

from trading.position import ExitReason, Position  # noqa: E402

failures: list[str] = []

MINT = Pubkey.from_string("So11111111111111111111111111111111111111112")


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


def _position(**kwargs: object) -> Position:
    return Position.create_from_buy_result(
        mint=MINT, symbol="TST", entry_price=1.0, quantity=10.0, **kwargs
    )


# A. Falling series, oversold exit.
falling = _position(rsi_period=14, rsi_exit_below=30.0)
for price in [100.0 - i for i in range(15)]:
    falling.record_price(price)
should_exit, reason = falling.should_exit(85.0)
check("oversold fires", should_exit, True)  # noqa: FBT003
check("oversold reason", reason, ExitReason.RSI)

# B. Rising series, overbought exit.
rising = _position(rsi_period=14, rsi_exit_above=70.0)
for price in [1.0 + i for i in range(15)]:
    rising.record_price(price)
should_exit, reason = rising.should_exit(15.0)
check("overbought fires", should_exit, True)  # noqa: FBT003
check("overbought reason", reason, ExitReason.RSI)

# C. No RSI config: same falling series never exits on RSI.
plain = _position()
for price in [100.0 - i for i in range(15)]:
    plain.record_price(price)
should_exit, reason = plain.should_exit(85.0)
check("default no rsi exit", should_exit, False)  # noqa: FBT003
check("default no reason", reason, None)

# D. Too few prices cannot fire.
short = _position(rsi_period=14, rsi_exit_below=30.0)
for price in [100.0 - i for i in range(5)]:
    short.record_price(price)
check("short history no exit", short.should_exit(95.0)[0], False)  # noqa: FBT003

# D2. record_price ignores non-positive.
short.record_price(0.0)
short.record_price(-1.0)
check("non-positive ignored", len(short.price_history), 5)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
