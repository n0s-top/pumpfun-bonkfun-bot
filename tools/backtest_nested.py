#!/usr/bin/env python3
"""Nested walk-forward backtest with a final, untouched holdout.

Selection is nested so the reported number is honest:

  * The last ``holdout_frac`` of the tape is a **final holdout** and is never
    read during selection.
  * On the rest, ``outer`` walk-forward splits each carve an inner-train /
    outer-test pair. For each outer split the config is chosen on the
    *inner* train only (an inner walk-forward), then scored once on the
    outer test.
  * The config with the best mean outer-test net_no_best is then evaluated
    **once** on the final holdout, which is reported as the result.

Read-only: replays recorded prices, moves no funds. Ingest is the same tape and
cost model as ``backtest_all.py`` so numbers are comparable.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtest_all import (
    ALL_FILES,
    Dataset,
    _make_model,
    build_entry_candidates,
    load_curated,
    metrics,
    relevant_indices,
    simulate,
)

BASE = {
    "size": 0.05,
    "fee": 0.0125,
    "tip": 0.0005,
    "buy_slip": 0.01,
    "sell_slip": 0.01,
    "impact": 0.5,
    "network_fee": 0.000005,
    "buy_priority_fee": 0.0,
    "sell_priority_fee": 0.0,
    "min_liq": 0.0,
}
COOLDOWN = 300.0
HOLDOUT_FRAC = 0.2
OUTER_SPLITS = (0.5, 0.7)  # inner-train fraction within the non-holdout region
INNER_SPLITS = (0.6, 0.8)
MIN_INNER_TRADES = 5

GRID = [
    {
        "tp": tp,
        "sl": sl,
        "hold": h,
        "trailing": tr,
        "breakeven": None,
        "max_open": mo,
        "runup": None,
    }
    for tp in (1.0, 2.0, 3.0)
    for sl in (0.2, 0.4)
    for h in (120.0, 300.0)
    for tr in (None, 0.2)
    for mo in (4, 8, 16)
]


def key(g: dict) -> tuple:
    return (g["tp"], g["sl"], g["hold"], g["trailing"], g["max_open"])


def label(g: dict) -> str:
    return (
        f"tp{g['tp']} sl{g['sl']} h{g['hold']:.0f} op{g['max_open']} tr{g['trailing']}"
    )


def eval_config(
    ds: Dataset, idx: np.ndarray, cand: np.ndarray, g: dict, min_liq: float
) -> dict:
    model = _make_model(
        BASE["size"],
        BASE["fee"],
        BASE["tip"],
        BASE["buy_slip"],
        BASE["sell_slip"],
        BASE["impact"],
        BASE["network_fee"],
        BASE["buy_priority_fee"],
        BASE["sell_priority_fee"],
        g["tp"],
        g["sl"],
        g["hold"],
    )
    w, loss, net, pnls = simulate(
        ds,
        idx,
        cand,
        model,
        trailing=g["trailing"],
        breakeven=g["breakeven"],
        max_open=g["max_open"],
        cooldown=COOLDOWN,
        runup=g["runup"],
        min_liq=min_liq,
    )
    return metrics(w, loss, net, pnls)


def select_inner(
    ds: Dataset, idx_inner: np.ndarray, cand: np.ndarray, min_liq: float
) -> tuple | None:
    """Pick the config with the best mean net_no_best across inner splits."""
    scores: dict[tuple, list[float]] = {}
    n = len(idx_inner)
    for frac in INNER_SPLITS:
        cut = int(n * frac)
        split_ts = ds.ts[idx_inner[cut]] if cut < n else np.inf
        idx_test = idx_inner[ds.ts[idx_inner] >= split_ts]
        for g in GRID:
            m = eval_config(ds, idx_test, cand, g, min_liq)
            if m["n"] >= MIN_INNER_TRADES:
                scores.setdefault(key(g), []).append(m["net_no_best"])
    if not scores:
        return None
    return max(scores.items(), key=lambda kv: float(np.mean(kv[1])))[0]


def main() -> int:
    ds = Dataset.load([Path(n) for n in ALL_FILES])
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    print(f"curated wallets: {len(curated)}  records: {len(ds.order)}\n")

    holdout_start = int(len(ds.order) * (1.0 - HOLDOUT_FRAC))
    holdout_ts = ds.ts[ds.order[holdout_start]]
    print(f"final holdout: last {HOLDOUT_FRAC:.0%} (ts >= {holdout_ts})\n")

    families = {"sniper": None, "curated": curated}
    for fam, proven in families.items():
        cand = build_entry_candidates(ds, proven)
        idx = relevant_indices(ds, cand)
        idx_region = idx[ds.ts[idx] < holdout_ts]
        idx_holdout = idx[ds.ts[idx] >= holdout_ts]

        # Collect the inner-selected config's outer-test score per outer split.
        per_split: dict[tuple, list[float]] = {}
        for outer_frac in OUTER_SPLITS:
            cut = int(len(idx_region) * outer_frac)
            split_ts = ds.ts[idx_region[cut]] if cut < len(idx_region) else np.inf
            idx_inner = idx_region[ds.ts[idx_region] < split_ts]
            idx_outer_test = idx_region[ds.ts[idx_region] >= split_ts]
            chosen = select_inner(ds, idx_inner, cand, BASE["min_liq"])
            if chosen is None:
                continue
            chosen_g = dict(
                zip(("tp", "sl", "hold", "trailing", "max_open"), chosen, strict=True)
            )
            chosen_g["breakeven"] = None
            chosen_g["runup"] = None
            m = eval_config(ds, idx_outer_test, cand, chosen_g, BASE["min_liq"])
            per_split.setdefault(chosen, []).append(m["net_no_best"])
            print(
                f"[{fam}] outer {outer_frac:.0%}: chose {label(chosen_g)} "
                f"-> outer_test no_best={m['net_no_best']:+.4f} n={m['n']}"
            )

        if not per_split:
            print(f"[{fam}] no outer split produced a config\n")
            continue
        # Config with the best mean outer-test net_no_best wins selection.
        best_key = max(
            per_split.items(),
            key=lambda kv: float(np.mean(kv[1])),
        )[0]
        chosen = dict(
            zip(("tp", "sl", "hold", "trailing", "max_open"), best_key, strict=True)
        )
        chosen["breakeven"] = None
        chosen["runup"] = None
        holdout_m = eval_config(ds, idx_holdout, cand, chosen, BASE["min_liq"])
        print(f"\n[{fam}] SELECTED {label(chosen)}")
        print(
            f"[{fam}] FINAL HOLDOUT (untouched): {label(chosen)} -> "
            f"net={holdout_m['net']:+.4f} no_best={holdout_m['net_no_best']:+.4f} "
            f"win%={holdout_m['win_rate']:.1f} pf={holdout_m['pf']:.2f} n={holdout_m['n']}\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
