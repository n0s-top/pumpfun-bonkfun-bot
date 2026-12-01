#!/usr/bin/env python3
"""Run backtest_mako.py with multiple TP/SL combinations to find optimal parameters."""

import subprocess
import sys

def run_backtest(tp, sl, size=0.01):
    result = subprocess.run(
        [sys.executable, "tools/backtest_mako.py", "rec_demo.jsonl", 
         "--tp", str(tp), "--sl", str(sl), "--size", str(size)],
        capture_output=True, text=True, cwd="."
    )
    return result.stdout

def parse_results(output):
    lines = output.strip().split('\n')
    data = {}
    for line in lines:
        if '=' in line:
            parts = line.split('=', 1)
            if len(parts) == 2:
                k, v = parts
                data[k.strip()] = v.strip()
    return data

def main():
    tps = [0.2, 0.3, 0.5, 1.0, 2.0]
    sls = [0.1, 0.2, 0.3, 0.5]
    size = 0.01

    print(f"{'TP':>6} {'SL':>6} {'Wins':>6} {'Losses':>8} {'Open':>6} {'Win%':>8} {'Realized':>12} {'Unrealized':>12} {'Net':>10}")
    print("-" * 90)

    best_net = -999
    best_params = None

    for tp in tps:
        for sl in sls:
            output = run_backtest(tp, sl, size)
            data = parse_results(output)

            try:
                wins = int(data.get('wins', 0))
                losses = int(data.get('losses', 0))
                open_pos = int(data.get('open', 0))
                win_rate_str = data.get('win_rate', '0').rstrip('%')
                win_rate = float(win_rate_str) if win_rate_str else 0
                realized = float(data.get('realized_sol', 0))
                unrealized = float(data.get('unrealized_sol', 0))
                net = float(data.get('net_sol', 0))

                print(f"{tp:>6.1f} {sl:>6.1f} {wins:>6} {losses:>8} {open_pos:>6} {win_rate:>7.1f}% {realized:>12.6f} {unrealized:>12.6f} {net:>10.6f}")

                if net > best_net:
                    best_net = net
                    best_params = (tp, sl, wins, losses, win_rate, realized, unrealized, net)
            except (ValueError, KeyError) as e:
                print(f"{tp:>6.1f} {sl:>6.1f} ERROR: {e} | data={data}")

    print("-" * 90)
    if best_params:
        tp, sl, wins, losses, win_rate, realized, unrealized, net = best_params
        print(f"BEST: TP={tp}, SL={sl} -> Net SOL={net:.6f}, Win%={win_rate:.1f}%, Wins={wins}, Losses={losses}")

if __name__ == "__main__":
    main()