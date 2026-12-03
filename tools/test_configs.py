#!/usr/bin/env python3
"""Run smart money copy backtest with different configs."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.smart_money_mako import load_entries, copy_backtest, select_wallets

entries = load_entries(Path("rec_free.jsonl"))
print(f"Loaded {len(entries)} entries")

proven, scores = select_wallets(entries, use_api=False, top=100, min_score=0)
print(f"Selected {len(proven)} proven wallets")

configs = [
    {"tp": 0.07, "sl": 0.15, "hold": 600, "name": "C7 (current)"},
    {"tp": 0.10, "sl": 0.10, "hold": 60, "name": "Tight"},
    {"tp": 0.20, "sl": 0.20, "hold": 120, "name": "Medium"},
    {"tp": 0.50, "sl": 0.30, "hold": 300, "name": "Wide"},
    {"tp": 1.00, "sl": 0.50, "hold": 600, "name": "Very Wide"},
]

print()
print(f"{'Config':<15} {'TP':>6} {'SL':>6} {'Hold':>6} {'Wins':>6} {'Losses':>8} {'Net':>12}")
print("-" * 70)

for cfg in configs:
    wins, losses, net, pnls = copy_backtest(
        entries,
        proven,
        scores,
        size_sol=0.05,
        fee=0.0125,
        tip_sol=0.0005,
        slippage=0.01,
        impact_per_sol=0.5,
        tp=cfg["tp"],
        sl=cfg["sl"],
        hold_seconds=cfg["hold"],
        max_open_positions=8,
    )
    name = cfg["name"]
    tp = cfg["tp"]
    sl = cfg["sl"]
    hold = cfg["hold"]
    print(f"{name:<15} {tp:>6.2f} {sl:>6.2f} {hold:>6.0f} {wins:>6} {losses:>8} {net:>12.6f}")