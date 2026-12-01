"""Offline verifier for signal & backtest (`src/trading/signal.py`).

No network, no wallet, no funds moved. Covers tokens_received/sol_received
curve math, TokenScore, DevWalletHistory, ReplayEngine.

Run:
    python tests/regression/verify_signal.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.signal import (  # noqa: E402
    DevWalletHistory,
    ReplayEngine,
    ReplayTrade,
    TokenScore,
    TradeEvent,
    sol_received,
    tokens_received,
)

failures = 0


def check(name: str, got, want) -> None:
    global failures
    if isinstance(want, float):
        ok = abs(got - want) < 1e-6
    else:
        ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


# 1. tokens_received: zero inputs -> 0.
check("tokens_received: zero pool sol -> 0", tokens_received(0, 100, 1), 0.0)
check("tokens_received: zero pool tokens -> 0", tokens_received(10, 0, 1), 0.0)
check("tokens_received: zero spend -> 0", tokens_received(10, 100, 0), 0.0)
check("tokens_received: negative -> 0", tokens_received(-1, 100, 1), 0.0)

# 2. tokens_received: positive for valid inputs.
tr = tokens_received(10.0, 1000.0, 1.0)
check("tokens_received: positive", tr > 0, True)
check("tokens_received: less than pool tokens", tr < 1000.0, True)

# 3. sol_received: zero inputs -> 0.
check("sol_received: zero pool sol -> 0", sol_received(0, 100, 1), 0.0)
check("sol_received: zero pool tokens -> 0", sol_received(10, 0, 1), 0.0)
check("sol_received: zero sold -> 0", sol_received(10, 100, 0), 0.0)
check("sol_received: sell all tokens -> 0", sol_received(10, 100, 100), 0.0)

# 4. sol_received: positive for valid partial sell.
sr = sol_received(10.0, 1000.0, 100.0)
check("sol_received: positive", sr > 0, True)

# 5. TokenScore: empty events -> zeros.
ts = TokenScore.from_events([])
check("TokenScore empty: unique_buyers 0", ts.unique_buyers, 0)
check("TokenScore empty: score 0", ts.score, 0.0)

# 6. TokenScore: counts buyers/sells correctly.
t0 = datetime(2026, 1, 1, 0, 0, 0)
t1 = t0 + timedelta(seconds=10)
t2 = t0 + timedelta(seconds=20)
events = [
    TradeEvent("M1", "A", "buy", 1.0, 100.0, t0),
    TradeEvent("M1", "B", "buy", 0.5, 50.0, t0 + timedelta(seconds=5)),
    TradeEvent("M1", "A", "sell", 0.3, 30.0, t0 + timedelta(seconds=10)),
]
ts = TokenScore.from_events(events, window_seconds=60)
check("TokenScore: unique_buyers 2", ts.unique_buyers, 2)
check("TokenScore: buy_count 2", ts.buy_count, 2)
check("TokenScore: sell_count 1", ts.sell_count, 1)
check("TokenScore: net_sol_flow 1.2", ts.net_sol_flow, 1.2)
check("TokenScore: buy_ratio 0.6667", round(ts.buy_ratio, 4), 0.6667)
check("TokenScore: score > 0", ts.score > 0, True)

# 7. TokenScore: window filters events.
ts2 = TokenScore.from_events(events, window_seconds=3)
check("TokenScore window: unique_buyers 1", ts2.unique_buyers, 1)
check("TokenScore window: buy_count 1", ts2.buy_count, 1)

# 8. DevWalletHistory: rug rate and serial deployer.
dw = DevWalletHistory()
dw.record("M1", True, False, t0)
dw.record("M2", False, True, t0 + timedelta(hours=1))
dw.record("M3", False, True, t0 + timedelta(hours=2))
check("DevWallet: launch_count 3", dw.launch_count, 3)
check("DevWallet: rug_count 2", dw.rug_count, 2)
check("DevWallet: grad_count 1", dw.grad_count, 1)
check("DevWallet: rug_rate 0.6667", round(dw.rug_rate, 4), 0.6667)
check("DevWallet: serial deployer (>2 in 24h)", dw.is_serial_deployer(24, 2), True)
check("DevWallet: risk_score > 50", dw.risk_score() > 50, True)

# 9. DevWalletHistory: not serial deployer with few launches.
dw2 = DevWalletHistory()
dw2.record("M1", True, False, t0)
check("DevWallet2: not serial", dw2.is_serial_deployer(24, 2), False)
check("DevWallet2: rug_rate 0", dw2.rug_rate, 0.0)

# 10. ReplayEngine: buy then sell realizes PnL.
re = ReplayEngine()
re.add_trade(ReplayTrade("M1", "buy", 1.0, 100.0, t0, fee_sol=0.01, slippage_sol=0.005))
re.add_trade(ReplayTrade("M1", "sell", 1.3, 100.0, t1, fee_sol=0.01, slippage_sol=0.005))
check("Replay: realized 30 - 0.015 = 29.985", round(re.realized_sol, 4), 29.985)
check("Replay: trade_count 2", re.trade_count(), 2)
check("Replay: open_positions 0", re.open_position_count(), 0)
check("Replay: total_fees 0.02", re.total_fees(), 0.02)
check("Replay: total_slippage 0.01", re.total_slippage(), 0.01)

# 11. ReplayEngine: buy only -> open position.
re2 = ReplayEngine()
re2.add_trade(ReplayTrade("M2", "buy", 1.0, 50.0, t0))
check("Replay2: open_positions 1", re2.open_position_count(), 1)
check("Replay2: realized 0", re2.realized_sol, 0.0)

# 12. ReplayEngine: partial sell.
re3 = ReplayEngine()
re3.add_trade(ReplayTrade("M3", "buy", 1.0, 100.0, t0))
re3.add_trade(ReplayTrade("M3", "sell", 1.5, 40.0, t1))
check("Replay3: realized 40*0.5=20", re3.realized_sol, 20.0)
check("Replay3: open 1 (partial)", re3.open_position_count(), 1)

# 13. ReplayEngine: summary.
s = re.summary()
check("Replay summary: trades 2", s["trades"], 2)
check("Replay summary: open_positions 0", s["open_positions"], 0)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")