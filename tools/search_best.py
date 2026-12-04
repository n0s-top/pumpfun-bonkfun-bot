#!/usr/bin/env python3
"""Deep strategy search: walk-forward across time splits + wide grid.

Loads the tape once, then for each train/test split and each family (sniper,
curated) evaluates a grid of exit configs. Ranks configs by the *average* net
across splits (robustness) and by the worst split, so a config that only wins
on one lucky window is not picked. Read-only.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtest_all import (  # noqa: E402
    ALL_FILES,
    Dataset,
    _make_model,
    build_entry_candidates,
    load_curated,
    metrics,
    relevant_indices,
    simulate,
)

SPLITS = [0.5, 0.6, 0.7, 0.8]
BASE = {
    "size": 0.05, "fee": 0.0125, "tip": 0.0005,
    "buy_slip": 0.01, "sell_slip": 0.01, "impact": 0.5,
    "network_fee": 0.000005, "buy_priority_fee": 0.0, "sell_priority_fee": 0.0,
}
COOLDOWN = 300.0

GRID = [
    {"tp": tp, "sl": sl, "hold": h, "trailing": tr, "breakeven": None,
     "max_open": mo, "runup": None, "min_liq": liq}
    for tp in (1.0, 2.0, 3.0)
    for sl in (0.2, 0.4)
    for h in (120.0, 300.0)
    for tr in (None, 0.2)
    for mo in (4, 8, 16)
    for liq in (0.5, 1.0)
]


def key(g: dict) -> tuple:
    return (g["tp"], g["sl"], g["hold"], g["trailing"], g["max_open"], g["min_liq"])


def label(g: dict) -> str:
    return (f"tp{g['tp']} sl{g['sl']} h{g['hold']:.0f} op{g['max_open']} "
            f"tr{g['trailing']} liq{g['min_liq']}")


def main() -> int:
    ds = Dataset.load([Path(n) for n in ALL_FILES])
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    print(f"curated wallets: {len(curated)}  records: {len(ds.order)}\n")

    families = {"sniper": None, "curated": curated}
    # per family: config key -> list of (split, net, no_best, n)
    results: dict[str, dict[tuple, list]] = {f: {} for f in families}

    for frac in SPLITS:
        cut = int(len(ds.order) * frac)
        split_ts = ds.ts[ds.order[cut]]
        print(f"===== split train {frac:.0%} / test {1-frac:.0%} =====")
        for fam, proven in families.items():
            cand = build_entry_candidates(ds, proven)
            idx = relevant_indices(ds, cand)
            idx_test = idx[ds.ts[idx] >= split_ts]
            best_net = None
            for g in GRID:
                model = _make_model(
                    BASE["size"], BASE["fee"], BASE["tip"],
                    BASE["buy_slip"], BASE["sell_slip"], BASE["impact"],
                    BASE["network_fee"], BASE["buy_priority_fee"],
                    BASE["sell_priority_fee"], g["tp"], g["sl"], g["hold"],
                )
                w, loss, net, pnls = simulate(
                    ds, idx_test, cand, model, trailing=g["trailing"],
                    breakeven=g["breakeven"], max_open=g["max_open"],
                    cooldown=COOLDOWN, runup=g["runup"], min_liq=g["min_liq"])
                m = metrics(w, loss, net, pnls)
                results[fam].setdefault(key(g), []).append((frac, m["net"], m["net_no_best"], m["n"]))
                if best_net is None or m["net"] > best_net[0]:
                    best_net = (m["net"], label(g), m["n"])
            print(f"  {fam}: best net {best_net[0]:+.4f}  [{best_net[1]}] n={best_net[2]}")

    # Aggregate by mean net across splits (require >=3 splits with n>=10)
    print("\n" + "=" * 72)
    print("ROBUST BEST (ranked by mean net across splits, min split net)")
    agg = []
    for fam, cfgs in results.items():
        for k, rows in cfgs.items():
            valid = [r for r in rows if r[3] >= 10]
            if len(valid) < 3:
                continue
            nets = [r[1] for r in valid]
            agg.append((fam, k, float(np.mean(nets)), float(np.min(nets)),
                        float(np.mean([r[2] for r in valid])), len(valid)))
    agg.sort(key=lambda r: r[2], reverse=True)
    for fam, k, mean_net, min_net, mean_nb, nsplit in agg[:12]:
        g = {"tp": k[0], "sl": k[1], "hold": k[2], "trailing": k[3],
             "max_open": k[4], "min_liq": k[5]}
        print(f"[{fam:<7}] {label(g):<34} mean_net={mean_net:+.4f} "
              f"min={min_net:+.4f} mean_noBest={mean_nb:+.4f} splits={nsplit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())