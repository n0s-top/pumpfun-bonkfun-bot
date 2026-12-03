#!/usr/bin/env python3
"""Backtest the curated smart-money wallets across ALL data files.

Loads the curated wallets from bots/smart_money_wallets.txt as the proven set
(leaderboard-proven, not the harsh synthetic judge), then runs the copy
backtest with the live C7 params and a small grid to confirm the best config
before risking real funds.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.smart_money_mako import copy_backtest, load_entries

DATA_FILES = [
    "rec_free.jsonl",
    "rec_overnight_20261202.jsonl",
    "rec_sm_backtest.jsonl",
    "rec_sm_test.jsonl",
]


def load_curated_wallets(path: Path) -> list[str]:
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def run(entries, proven, scores, tp, sl, hold):
    return copy_backtest(
        entries,
        proven,
        scores,
        size_sol=0.05,
        fee=0.0125,
        tip_sol=0.0005,
        slippage=0.01,
        impact_per_sol=0.5,
        tp=tp,
        sl=sl,
        hold_seconds=hold,
        max_open_positions=8,
        trailing_stop_percentage=0.20,
        breakeven_after_percentage=1.0,
    )


def main() -> int:
    wallets = load_curated_wallets(Path("bots/smart_money_wallets.txt"))
    scores = {w: 100.0 for w in wallets}
    proven = set(wallets)
    print(f"Curated proven wallets: {len(proven)}")

    entries = []
    for name in DATA_FILES:
        p = Path(name)
        if p.is_file():
            e = load_entries(p)
            entries.extend(e)
            print(f"  loaded {len(e)} from {name}")
    print(f"Total entries: {len(entries)}\n")

    configs = [
        ("C7", 0.07, 0.15, 600.0),
        ("Wide", 0.50, 0.30, 300.0),
        ("VeryWide", 1.00, 0.30, 60.0),
        ("Balanced", 0.30, 0.30, 120.0),
    ]

    print(f"{'Config':<10} {'TP':>5} {'SL':>5} {'Hold':>5} {'Wins':>6} {'Loss':>6} {'Net':>12}")
    print("-" * 62)
    results = []
    for name, tp, sl, hold in configs:
        wins, losses, net, _ = run(entries, proven, scores, tp, sl, hold)
        print(f"{name:<10} {tp:>5.2f} {sl:>5.2f} {hold:>5.0f} {wins:>6} {losses:>6} {net:>12.6f}")
        results.append((net, name, tp, sl, hold, wins, losses))

    results.sort(reverse=True)
    print("-" * 62)
    net, name, tp, sl, hold, wins, losses = results[0]
    print(f"BEST: {name} TP={tp:.2f} SL={sl:.2f} Hold={hold:.0f}s -> Net={net:.6f} SOL (W={wins} L={losses})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())