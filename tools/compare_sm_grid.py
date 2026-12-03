"""Grid-compare smart-money copy exit configs on a mako JSONL export.

Reuses tools/smart_money_mako (load_entries, select_wallets, copy_backtest) so
the cost model matches the live trader. Read-only: replays recorded prices.

Usage:
    python tools/compare_sm_grid.py rec_free.jsonl
    python tools/compare_sm_grid.py rec_free.jsonl --wallets-file bots/smart_money_wallets.txt
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from smart_money_mako import (  # noqa: E402
    DEFAULT_FEE,
    copy_backtest,
    load_entries,
    select_wallets,
)

# (label, tp, sl, trail, breakeven, hold)
GRID = [
    ("A tp1.0 tr0.10 be0.5 h300", 1.0, 0.15, 0.10, 0.5, 300),
    ("B tp10 tr0.30 be1.0 h900", 10.0, 0.15, 0.30, 1.0, 900),
    ("C tp5 tr0.20 be1.0 h600", 5.0, 0.15, 0.20, 1.0, 600),
    ("D tp1.5 tr0.15 be0.5 h300", 1.5, 0.15, 0.15, 0.5, 300),
    ("E tp1.0 tr0.20 be1.0 h600", 1.0, 0.15, 0.20, 1.0, 600),
    ("F tp2.0 tr0.25 be1.0 h900", 2.0, 0.15, 0.25, 1.0, 900),
    ("G tp10 tr0.40 be1.0 h1200", 10.0, 0.10, 0.40, 1.0, 1200),
    ("H tp1.0 tr0.10 be0.5 h120", 1.0, 0.15, 0.10, 0.5, 120),
]


def main() -> int:
    ap = argparse.ArgumentParser(description="Grid-compare SM copy configs")
    ap.add_argument("path")
    ap.add_argument("--train-frac", type=float, default=0.7)
    ap.add_argument("--top", type=int, default=50)
    ap.add_argument("--min-score", type=float, default=50.0)
    ap.add_argument("--size", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--tip", type=float, default=0.001)
    ap.add_argument("--slippage", type=float, default=0.01)
    ap.add_argument("--impact", type=float, default=0.5)
    ap.add_argument("--runup", type=float, default=0.5)
    ap.add_argument("--max-lines", type=int, default=None)
    ap.add_argument("--wallets-file", type=str, default=None)
    args = ap.parse_args()

    entries = load_entries(Path(args.path), args.max_lines)
    with_wallet = [e for e in entries if e.user]
    cut = int(len(with_wallet) * args.train_frac)
    train, test = with_wallet[:cut], with_wallet[cut:]
    first_prices: dict[str, float] = {}
    for e in train:
        first_prices.setdefault(e.mint, e.price)

    proven, scores = select_wallets(
        train, False, args.top, args.min_score, args.wallets_file, None
    )
    print(f"\n=== {Path(args.path).name} entries={len(with_wallet)} test={len(test)} "
          f"proven={len(proven)} size={args.size} fee={args.fee} tip={args.tip} "
          f"slip={args.slippage} impact={args.impact} runup={args.runup} ===")

    rows = []
    for label, tp, sl, trail, be, hold in GRID:
        w, l, net, pnls = copy_backtest(
            test, proven, scores, args.size, args.fee, args.tip, args.slippage,
            args.impact, tp, sl, hold, args.runup, first_prices, 0.0, None, True,
            trail, be, 100000,
        )
        best = max(pnls) if pnls else 0.0
        total = w + l
        wr = (w / total * 100) if total else 0.0
        rows.append((label, len(pnls), wr, net, net - best))

    rows.sort(key=lambda r: r[3], reverse=True)
    print(f"{'config':<30}{'n':>5}{'win%':>7}{'net_sol':>13}{'no_best':>13}")
    for label, n, wr, net, nb in rows:
        print(f"{label:<30}{n:>5}{wr:>6.1f}%{net:>13.4f}{nb:>13.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())