#!/usr/bin/env python3
"""Compare smart-money copy PnL with and without the RSI exit.

Runs the same copy backtest twice over one Mako JSONL file — once with the RSI
exit off (baseline) and once with it on — using identical sizing, fees, TP/SL
and hold. Prints wins, losses, net and net-without-best-trade for each so the
upgrade's effect is isolated. No funds move.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.smart_money_mako import copy_backtest, load_entries

DEFAULT_WALLETS = "bots/smart_money_wallets.txt"


def _proven(path: Path) -> set[str]:
    wallets: set[str] = set()
    if not path.is_file():
        return wallets
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            wallets.add(line.split()[0])
    return wallets


def _net_without_best(pnls: list[float]) -> float:
    if not pnls:
        return 0.0
    return sum(pnls) - max(pnls)


def _run(
    entries: list, proven: set[str], **overrides: object
) -> tuple[int, int, float, float]:
    wins, losses, net, pnls = copy_backtest(
        entries,
        proven,
        {},
        0.02,
        0.0125,
        0.0005,
        0.10,
        0.5,
        3.0,
        0.40,
        120.0,
        max_entry_runup_pct=1.0,
        cooldown_seconds=0.0,
        max_daily_loss_sol=0.15,
        wallet_score_multiplier=True,
        trailing_stop_percentage=None,
        breakeven_after_percentage=None,
        max_open_positions=8,
        **overrides,
    )
    return wins, losses, net, _net_without_best(pnls)


def _print(label: str, result: tuple[int, int, float, float]) -> None:
    wins, losses, net, net_ex = result
    total = wins + losses
    win_pct = (wins / total * 100) if total else 0.0
    print(
        f"{label:>10}: wins={wins:>4} losses={losses:>4} "
        f"win%={win_pct:5.1f} net={net:+.4f} net_ex_best={net_ex:+.4f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare copy PnL with/without RSI exit"
    )
    parser.add_argument("path", nargs="?", default="rec_sm_test.jsonl")
    parser.add_argument("--wallets", default=DEFAULT_WALLETS)
    parser.add_argument("--rsi-period", type=int, default=14)
    parser.add_argument("--rsi-below", type=float, default=30.0)
    parser.add_argument("--rsi-above", type=float, default=70.0)
    args = parser.parse_args()

    path = Path(args.path)
    if not path.is_file():
        print(f"file not found: {path}")
        return 1
    proven = _proven(Path(args.wallets))
    print(f"file: {path}")
    print(f"proven wallets: {len(proven)}")

    entries = load_entries(path)
    print(f"entries: {len(entries)}\n")

    baseline = _run(entries, proven)
    upgraded = _run(
        entries,
        proven,
        rsi_period=args.rsi_period,
        rsi_exit_below=args.rsi_below,
        rsi_exit_above=args.rsi_above,
    )

    _print("baseline", baseline)
    _print(
        f"RSI {args.rsi_period}/{args.rsi_below:.0f}/{args.rsi_above:.0f}",
        upgraded,
    )
    print(f"\ndelta net: {upgraded[2] - baseline[2]:+.4f} SOL")
    print(f"delta net_ex_best: {upgraded[3] - baseline[3]:+.4f} SOL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
