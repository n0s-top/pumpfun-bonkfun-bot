"""Compare exit-strategy grids on a mako JSONL export.

Runs tools/backtest_mako.backtest() across a grid of TP/SL, hold-time and
scale-out settings and prints one sortable table. Read-only: replays recorded
prices, moves no funds. Same net-fee model as backtest_mako.

Usage:
    python tools/compare_strategies.py rec_free.jsonl
    python tools/compare_strategies.py rec_free.jsonl --slippage 0.02 --tip 0.00001
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_mako import DEFAULT_FEE, backtest, load_wallets  # noqa: E402

# (label, tp, sl, hold_seconds, partial)
GRID = [
    ("tp30/sl30", 0.30, 0.30, None, False),
    ("tp50/sl30", 0.50, 0.30, None, False),
    ("tp30/sl50", 0.30, 0.50, None, False),
    ("tp100/sl50", 1.00, 0.50, None, False),
    ("tp30/sl30 hold60", 0.30, 0.30, 60, False),
    ("tp30/sl30 hold120", 0.30, 0.30, 120, False),
    ("tp50/sl30 hold120", 0.50, 0.30, 120, False),
    ("tp30/sl30 hold300", 0.30, 0.30, 300, False),
    ("tp30/sl30 ladder", 0.30, 0.30, None, True),
    ("tp50/sl30 ladder", 0.50, 0.30, None, True),
    ("tp30/sl30 ladder hold120", 0.30, 0.30, 120, True),
]


def _row(label: str, res) -> tuple:
    total = res.wins + res.losses
    win_rate = (res.wins / total * 100) if total else 0.0
    net = res.realized_sol + res.unrealized_sol
    return (label, res.wins + res.losses + res.opens, win_rate, net, res.realized_sol)


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare exit-strategy grids")
    ap.add_argument("path", help="Path to rec_*.jsonl")
    ap.add_argument("--size", type=float, default=0.0001)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--slippage", type=float, default=0.0)
    ap.add_argument("--tip", type=float, default=0.0)
    ap.add_argument("--impact", type=float, default=0.0)
    ap.add_argument("--latency-trades", type=int, default=0)
    ap.add_argument("--max-lines", type=int, default=None)
    ap.add_argument(
        "--wallets-file",
        type=str,
        default=None,
        help="Only copy buys from wallets listed in this file (SMW strategy)",
    )
    args = ap.parse_args()

    path = Path(args.path)
    wallets = load_wallets(Path(args.wallets_file)) if args.wallets_file else None
    rows = []
    for label, tp, sl, hold, partial in GRID:
        res = backtest(
            path,
            tp,
            sl,
            args.size,
            args.max_lines,
            args.fee,
            hold,
            partial,
            args.latency_trades,
            args.slippage,
            args.tip,
            args.impact,
            wallets,
        )
        rows.append(_row(label, res))

    rows.sort(key=lambda r: r[3], reverse=True)
    print(f"\n=== {path.name} (size={args.size} fee={args.fee} slip={args.slippage} "
          f"tip={args.tip} impact={args.impact} latency={args.latency_trades} "
          f"wallets={'SMW' if wallets else 'all'}) ===")
    print(f"{'strategy':<28}{'trades':>8}{'win%':>8}{'net_sol':>14}{'realized':>14}")
    for label, trades, win_rate, net, realized in rows:
        print(f"{label:<28}{trades:>8}{win_rate:>7.1f}%{net:>14.6f}{realized:>14.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())