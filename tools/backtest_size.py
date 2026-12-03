#!/usr/bin/env python3
"""Size + max_open sweep on curated wallets for max absolute profit.

The copy edge is small per trade; absolute profit scales with size and the
number of concurrent positions. Fits within the 50% balance cap (0.865 SOL).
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

FEE = 0.0125
TIP = 0.0005
SLIP = 0.01
IMPACT = 0.5
TP = 0.30
SL = 0.30
HOLD = 120.0
BALANCE = 0.865
CAP = 0.5  # max_balance_usage_pct


def load_curated(path: Path) -> list[str]:
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def main() -> int:
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    scores = {w: 100.0 for w in curated}
    proven = set(curated)

    entries = []
    for name in DATA_FILES:
        p = Path(name)
        if p.is_file():
            entries.extend(load_entries(p))
    print(f"Entries: {len(entries)} | curated: {len(curated)} | balance: {BALANCE} SOL\n")

    max_deploy = BALANCE * CAP
    print(f"Max deployable (50% cap): {max_deploy:.3f} SOL\n")
    print(f"{'Size':>6} {'Open':>5} {'Deploy':>8} {'Wins':>6} {'Loss':>6} {'Net':>12} {'ROI':>8}")
    results = []
    for size in (0.05, 0.10, 0.15, 0.20):
        for mo in (4, 8, 12, 16):
            deploy = size * mo
            if deploy > max_deploy:
                continue
            w, l, net, _ = copy_backtest(
                entries, proven, scores,
                size_sol=size, fee=FEE, tip_sol=TIP, slippage=SLIP,
                impact_per_sol=IMPACT, tp=TP, sl=SL, hold_seconds=HOLD,
                max_open_positions=mo,
            )
            roi = net / deploy * 100 if deploy > 0 else 0
            print(f"{size:>6.2f} {mo:>5} {deploy:>8.3f} {w:>6} {l:>6} {net:>12.6f} {roi:>7.1f}%")
            results.append((net, size, mo, deploy, w, l, roi))

    results.sort(reverse=True)
    print("\n=== BEST absolute net ===")
    net, size, mo, deploy, w, l, roi = results[0]
    print(f"Size={size} Open={mo} Deploy={deploy:.3f} -> Net={net:.6f} (W={w} L={l}, ROI={roi:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())