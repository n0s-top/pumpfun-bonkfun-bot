"""Verify smart-money copy prices require a SOL-quoted TradeEvent."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.smart_money_copy_trader import (  # noqa: E402
    SOL_QUOTE_MINT,
    _trade_event_price,
)

failures: list[str] = []


def check(name: str, got: object, want: object) -> None:
    passed = got == want
    if isinstance(want, float):
        passed = abs(float(got) - want) < 1e-12
    if not passed:
        failures.append(name)
    print(f"{'PASS' if passed else 'FAIL'} {name}: got={got!r} want={want!r}")


sol_trade = {
    "quote_mint": SOL_QUOTE_MINT,
    "quote_amount": 500_000_000,
    "token_amount": 1_000_000_000,
}
check("SOL quote uses TradeEvent amounts", _trade_event_price(sol_trade), 0.0005)
check(
    "non-SOL quote is not mispriced as SOL",
    _trade_event_price({**sol_trade, "quote_mint": "USDC"}),
    None,
)
check("unknown quote is refused", _trade_event_price({"token_amount": 1}), None)
check(
    "zero quote amount is not a price",
    _trade_event_price({**sol_trade, "quote_amount": 0}),
    None,
)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
