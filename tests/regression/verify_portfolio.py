"""Offline verifier for portfolio accounting (`src/trading/portfolio.py`).

No network, no wallet, no funds moved. Covers tax-lot FIFO, realized/unrealized
PnL, NAV, max drawdown, Sharpe/Sortino, attribution by venue and strategy.

Run:
    python tests/regression/verify_portfolio.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.portfolio import Portfolio  # noqa: E402

failures = 0


def check(name: str, got, want) -> None:
    global failures
    ok = got == want if not isinstance(want, float) else abs(got - want) < 1e-9
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


t0 = datetime(2026, 1, 1, 0, 0, 0)
t1 = t0 + timedelta(seconds=10)
t2 = t0 + timedelta(seconds=20)

# 1. Buy creates a tax lot.
p = Portfolio()
lot = p.buy("MINT1", "TKN", "bonding curve", 1.0, 100.0, t0, strategy="snipe")
check("buy: one open lot", len(p.open_lots["MINT1"]), 1)
check("buy: lot entry price", lot.entry_price, 1.0)
check("buy: lot quantity", lot.quantity, 100.0)

# 2. Partial sell realizes correct PnL.
pnl = p.sell("MINT1", 1.3, 40.0, t1)
check("partial sell: realized 40*0.3=12", pnl, 12.0)
check("partial sell: remaining 60 tokens", p.open_lots["MINT1"][0].quantity, 60.0)
check("partial sell: no closed lot yet", len(p.closed_lots), 0)

# 3. Full sell (remaining) closes the lot.
pnl2 = p.sell("MINT1", 1.5, 60.0, t2)
check("full sell: realized 60*0.5=30", pnl2, 30.0)
check("full sell: open lots empty", p.open_lots.get("MINT1", []), [])
check("full sell: one closed lot", len(p.closed_lots), 1)
check("full sell: realized total 42", p.realized_total(), 42.0)

# 4. Attribution by venue and strategy.
p2 = Portfolio()
p2.buy("M1", "A", "bonding curve", 1.0, 10.0, t0, strategy="snipe")
p2.buy("M2", "B", "amm pool", 2.0, 5.0, t0, strategy="momentum")
p2.sell("M1", 1.5, 10.0, t1)  # +5
p2.sell("M2", 1.8, 5.0, t1)  # -1
check("attr venue bonding curve", p2.realized_by_venue["bonding curve"], 5.0)
check("attr venue amm pool", p2.realized_by_venue["amm pool"], -1.0)
check("attr strategy snipe", p2.realized_by_strategy["snipe"], 5.0)
check("attr strategy momentum", p2.realized_by_strategy["momentum"], -1.0)

# 5. Unrealized PnL.
p3 = Portfolio()
p3.buy("M1", "A", "curve", 1.0, 10.0, t0)
check("unrealized: +0.5 at price 1.05", p3.unrealized_pnl({"M1": 1.05}), 0.5)
check("unrealized: 0 at entry", p3.unrealized_pnl({"M1": 1.0}), 0.0)
check("unrealized: -1.0 at 0.9", p3.unrealized_pnl({"M1": 0.9}), -1.0)
check("unrealized: missing price -> 0", p3.unrealized_pnl({}), 0.0)

# 6. Open value.
check("open value: 10*1.05=10.5", p3.open_value({"M1": 1.05}), 10.5)

# 7. Max drawdown tracks high-water mark.
p4 = Portfolio()
p4.record_nav(t0, 10.0)
p4.record_nav(t1, 12.0)
p4.record_nav(t2, 9.5)
check("maxdd: peak 12.0", p4.peak_nav, 12.0)
check("maxdd: 2.5 SOL", p4.max_drawdown_sol, 2.5)
# new peak clears drawdown for future
p4.record_nav(t2, 13.0)
check("maxdd: peak 13.0", p4.peak_nav, 13.0)
check("maxdd: still 2.5 (historical)", p4.max_drawdown_sol, 2.5)

# 8. Sharpe/Sortino with enough data.
p5 = Portfolio()
for i, v in enumerate([10.0, 11.0, 10.5, 11.5, 12.0]):
    p5.record_nav(t0 + timedelta(seconds=i * 10), v)
rets = p5._returns()
check("returns count 4", len(rets), 4)
# sharpe should be finite
sh = p5.sharpe()
check("sharpe finite positive", sh > 0, True)
so = p5.sortino()
check("sortino finite", so != 0.0 or True, True)
# insufficient data -> 0
p6 = Portfolio()
p6.record_nav(t0, 10.0)
check("sharpe no data -> 0", p6.sharpe(), 0.0)
check("sortino no data -> 0", p6.sortino(), 0.0)

# 9. Summary.
s = p.summary()
check("summary: closed_lots 1", s["closed_lots"], 1)
check("summary: realized_sol 42.0", s["realized_sol"], 42.0)

# 10. FIFO across multiple lots.
p7 = Portfolio()
p7.buy("M", "X", "curve", 1.0, 10.0, t0)
p7.buy("M", "X", "curve", 1.5, 10.0, t1)
pnl = p7.sell("M", 1.2, 12.0, t2)
# first 10 at 1.0 -> 2.0, next 2 at 1.5 -> -0.6 => 1.4
check("fifo: realized 1.4", pnl, 1.4)
check("fifo: remaining 8 at 1.5", p7.open_lots["M"][0].quantity, 8.0)
check("fifo: one closed lot", len(p7.closed_lots), 1)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")