#!/usr/bin/env python3
"""Run realistic TP/SL grid searches over a Mako JSONL file."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.backtest_mako import backtest


def main() -> int:
    parser = argparse.ArgumentParser(description="Grid search pump.fun backtest")
    parser.add_argument("path", nargs="?", default="rec_sm_backtest.jsonl")
    parser.add_argument("--size", type=float, default=0.05)
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--tip", type=float, default=0.0005)
    parser.add_argument("--slippage", type=float, default=0.01)
    parser.add_argument("--impact", type=float, default=0.5)
    parser.add_argument("--latency-trades", type=int, default=1)
    args = parser.parse_args()

    path = Path(args.path)
    if not path.is_file():
        print(f"file not found: {path}")
        return 1

    print(
        f"{'TP':>6} {'SL':>6} {'Hold':>6} {'Wins':>6} "
        f"{'Losses':>8} {'Open':>6} {'Win%':>8} {'Net':>12}"
    )
    print("-" * 82)

    best = None
    for tp in (0.1, 0.2, 0.3, 0.5, 1.0, 2.0):
        for sl in (0.1, 0.2, 0.3, 0.5):
            for hold in (60.0, 120.0, 300.0):
                result = backtest(
                    path,
                    tp,
                    sl,
                    args.size,
                    fee=args.fee,
                    hold_seconds=hold,
                    partial=True,
                    latency_trades=args.latency_trades,
                    slippage=args.slippage,
                    tip_sol=args.tip,
                    impact_per_sol=args.impact,
                )
                closed = result.wins + result.losses
                win_rate = result.wins / closed * 100 if closed else 0.0
                net = result.realized_sol + result.unrealized_sol
                print(
                    f"{tp:>6.1f} {sl:>6.1f} {hold:>6.0f} "
                    f"{result.wins:>6} {result.losses:>8} {result.opens:>6} "
                    f"{win_rate:>7.1f}% {net:>12.6f}"
                )
                if best is None or net > best[0]:
                    best = (net, tp, sl, hold, win_rate, closed)

    print("-" * 82)
    if best:
        net, tp, sl, hold, win_rate, closed = best
        print(
            f"BEST: TP={tp:.1f}, SL={sl:.1f}, Hold={hold:.0f}s "
            f"-> Net SOL={net:.6f}, Win%={win_rate:.1f}%, Closed={closed}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
