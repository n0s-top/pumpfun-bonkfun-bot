#!/usr/bin/env python3
"""Grid search for smart money copy strategy."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.smart_money_mako import load_entries, copy_backtest, select_wallets

entries = load_entries(Path("rec_free.jsonl"))
print(f"Loaded {len(entries)} entries")

proven, scores = select_wallets(entries, use_api=False, top=100, min_score=0)
print(f"Selected {len(proven)} proven wallets")

# Grid search
tps = [0.07, 0.10, 0.20, 0.30, 0.50, 1.00]
sls = [0.10, 0.15, 0.20, 0.30, 0.50]
holds = [60, 120, 300, 600]

print()
print(f"{'TP':>6} {'SL':>6} {'Hold':>6} {'Wins':>6} {'Losses':>8} {'Net':>12}")
print("-" * 60)

best = None
for tp in tps:
    for sl in sls:
        for hold in holds:
            wins, losses, net, pnls = copy_backtest(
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
            )
            print(f"{tp:>6.2f} {sl:>6.2f} {hold:>6.0f} {wins:>6} {losses:>8} {net:>12.6f}")
            if best is None or net > best[0]:
                best = (net, tp, sl, hold, wins, losses)

print("-" * 60)
if best:
    net, tp, sl, hold, wins, losses = best
    print(f"BEST: TP={tp:.2f}, SL={sl:.2f}, Hold={hold:.0f}s -> Net={net:.6f} SOL, Wins={wins}, Losses={losses}")