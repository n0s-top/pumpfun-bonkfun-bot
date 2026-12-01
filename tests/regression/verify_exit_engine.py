"""Offline verifier for the exit engine additions (`src/trading/position.py`).

No network, no wallet, no funds moved. Covers:
1. Take-profit still fires at target.
2. Stop-loss still fires at target.
3. Breakeven moves stop to entry after +X% and fires at breakeven.
4. Trailing stop fires when price drops X% from the session peak.
5. Time-stop fires after N seconds even if TP/SL never hit.
6. Max hold time still fires (separate from time-stop).
7. Invalid combinations (no conditions) never exit.

Run:
    python tests/regression/verify_exit_engine.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from solders.pubkey import Pubkey  # noqa: E402

from trading.position import ExitReason, Position  # noqa: E402

failures = 0


def check(name: str, got, want) -> None:
    global failures
    ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


mint = Pubkey.from_string("11111111111111111111111111111111")

# 1. Take-profit.
pos = Position.create_from_buy_result(mint, "TP", 1.0, 100, take_profit_percentage=0.3)
check("tp: below target no exit", pos.should_exit(1.29), (False, None))
check("tp: at target exit", pos.should_exit(1.30), (True, ExitReason.TAKE_PROFIT))
check("tp: above target exit", pos.should_exit(1.50), (True, ExitReason.TAKE_PROFIT))

# 2. Stop-loss.
pos = Position.create_from_buy_result(mint, "SL", 1.0, 100, stop_loss_percentage=0.3)
check("sl: above stop no exit", pos.should_exit(0.71), (False, None))
check("sl: at stop exit", pos.should_exit(0.70), (True, ExitReason.STOP_LOSS))
check("sl: below stop exit", pos.should_exit(0.50), (True, ExitReason.STOP_LOSS))

# 3. Breakeven: move SL to entry after +10%, then exit at entry.
pos = Position.create_from_buy_result(
    mint, "BE", 1.0, 100, stop_loss_percentage=0.3, breakeven_after_percentage=0.1
)
check("be: +10% no exit yet", pos.should_exit(1.10), (False, None))
check("be: SL moved to entry", pos.stop_loss_price, 1.0)
check("be: at entry after BE exit", pos.should_exit(1.00), (True, ExitReason.BREAKEVEN))
check("be: below entry after BE exit", pos.should_exit(0.99), (True, ExitReason.BREAKEVEN))

# 4. Trailing stop: trail 20% from peak.
pos = Position.create_from_buy_result(
    mint, "TR", 1.0, 100, trailing_stop_percentage=0.2
)
check("tr: peak updated at 1.5, no exit", pos.should_exit(1.5), (False, None))
check("tr: peak now 1.5", pos.peak_price, 1.5)
check("tr: 1.21 no exit (above 1.2)", pos.should_exit(1.21), (False, None))
check("tr: 1.20 exit trailing", pos.should_exit(1.20), (True, ExitReason.TRAILING_STOP))

# 5. Time-stop: exit after 60s.
pos = Position.create_from_buy_result(mint, "TS", 1.0, 100, time_stop_seconds=60)
pos.entry_time = datetime.utcnow() - timedelta(seconds=59)
check("ts: 59s no exit", pos.should_exit(1.0), (False, None))
pos.entry_time = datetime.utcnow() - timedelta(seconds=60)
check("ts: 60s exit", pos.should_exit(1.0), (True, ExitReason.TIME_STOP))

# 6. Max hold time still works, separate from time-stop.
pos = Position.create_from_buy_result(mint, "MH", 1.0, 100, max_hold_time=120)
pos.entry_time = datetime.utcnow() - timedelta(seconds=119)
check("mh: 119s no exit", pos.should_exit(1.0), (False, None))
pos.entry_time = datetime.utcnow() - timedelta(seconds=120)
check("mh: 120s exit", pos.should_exit(1.0), (True, ExitReason.MAX_HOLD_TIME))

# 7. No conditions -> never exit.
pos = Position.create_from_buy_result(mint, "N", 1.0, 100)
check("no conditions: 1.5 no exit", pos.should_exit(1.5), (False, None))
check("no conditions: 0.5 no exit", pos.should_exit(0.5), (False, None))

# 8. Inactive position never exits.
pos = Position.create_from_buy_result(mint, "I", 1.0, 100, take_profit_percentage=0.1)
pos.close_position(1.2, ExitReason.TAKE_PROFIT)
check("inactive: no exit", pos.should_exit(2.0), (False, None))

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")