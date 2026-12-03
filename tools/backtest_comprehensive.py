#!/usr/bin/env python3
"""Comprehensive strategy backtest: find a config with real edge.

Compares, on ALL data:
  1. Copy ALL wallets (>= MIN_TRADES) vs curated 60 vs random baseline.
  2. A wide grid (TP/SL/hold/max_open) on the best wallet set.
  3. Per-wallet copy-profit ranking (Buildrr approach) to pick copyable wallets.

The point: a leaderboard wallet's own PnL is not copy PnL. Rank by what a
late, fee-paying copy would have made, not by the wallet's own return.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.smart_money_mako import (
    build_reputation,
    copy_backtest,
    judge,
    load_entries,
    random_baseline,
)

DATA_FILES = [
    "rec_free.jsonl",
    "rec_overnight_20261202.jsonl",
    "rec_sm_backtest.jsonl",
    "rec_sm_test.jsonl",
]

SIZE = 0.05
FEE = 0.0125
TIP = 0.0005
SLIP = 0.01
IMPACT = 0.5


def load_curated(path: Path) -> list[str]:
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def cb(entries, proven, scores, tp, sl, hold, max_open):
    return copy_backtest(
        entries, proven, scores,
        size_sol=SIZE, fee=FEE, tip_sol=TIP, slippage=SLIP,
        impact_per_sol=IMPACT, tp=tp, sl=sl, hold_seconds=hold,
        max_open_positions=max_open,
    )


def main() -> int:
    entries = []
    for name in DATA_FILES:
        p = Path(name)
        if p.is_file():
            entries.extend(load_entries(p))
    print(f"Total entries: {len(entries)}")

    # Wallet universe: every wallet that is a first-buyer of >= MIN_TRADES coins.
    outcomes = judge(entries)
    rep = build_reputation(entries, outcomes)
    universe = {w for w, s in rep.items() if (s.wins + s.duds) >= 12}
    scores_all = {w: 100.0 for w in universe}
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    scores_cur = {w: 100.0 for w in curated}
    print(f"Universe (>=12 trades): {len(universe)} wallets | curated: {len(curated)}")

    print("\n=== Wallet-set comparison (Balanced TP30/SL30/hold120, max_open8) ===")
    for label, proven, scores in [
        ("Curated60", set(curated), scores_cur),
        ("UniverseAll", universe, scores_all),
    ]:
        w, l, net, _ = cb(entries, proven, scores, 0.30, 0.30, 120.0, 8)
        print(f"  {label:<12} W={w} L={l} Net={net:+.5f}")

    # Random baseline on the universe.
    rw, rl, rnet, _ = random_baseline(
        entries, universe, scores_all,
        size_sol=SIZE, fee=FEE, tip_sol=TIP, slippage=SLIP,
        impact_per_sol=IMPACT, tp=0.30, sl=0.30, hold_seconds=120.0,
        max_open_positions=8,
    )
    print(f"  {'Random':<12} W={rw} L={rl} Net={rnet:+.5f}")

    # Wide grid on the universe (the copyable set).
    print("\n=== Grid on Universe (copyable wallets) ===")
    print(f"{'TP':>5} {'SL':>5} {'Hold':>5} {'Open':>5} {'Wins':>6} {'Loss':>6} {'Net':>12}")
    best = None
    for tp in (0.15, 0.30, 0.50, 1.0):
        for sl in (0.15, 0.30, 0.50):
            for hold in (60.0, 120.0, 300.0):
                for mo in (4, 8, 16):
                    w, l, net, _ = cb(entries, universe, scores_all, tp, sl, hold, mo)
                    if best is None or net > best[0]:
                        best = (net, tp, sl, hold, mo, w, l)
    # print top configs
    results = []
    for tp in (0.15, 0.30, 0.50, 1.0):
        for sl in (0.15, 0.30, 0.50):
            for hold in (60.0, 120.0, 300.0):
                for mo in (4, 8, 16):
                    w, l, net, _ = cb(entries, universe, scores_all, tp, sl, hold, mo)
                    results.append((net, tp, sl, hold, mo, w, l))
    results.sort(reverse=True)
    for net, tp, sl, hold, mo, w, l in results[:10]:
        print(f"{tp:>5.2f} {sl:>5.2f} {hold:>5.0f} {mo:>5} {w:>6} {l:>6} {net:>12.6f}")

    print("\n=== BEST overall ===")
    net, tp, sl, hold, mo, w, l = results[0]
    print(f"TP={tp:.2f} SL={sl:.2f} Hold={hold:.0f}s MaxOpen={mo} -> Net={net:.6f} (W={w} L={l})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())