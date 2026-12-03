#!/usr/bin/env python3
"""Robustness sweep for the all-data backtest winner.

Loads the tape once, then evaluates a handful of candidate configs across
several train/test time splits (plus per-file slices) so a config that only
wins on one lucky split is exposed. For each config it reports net, net after
removing the best trade, trade count, win rate and profit factor, and the
matching random-wallet baseline for the copy families.

Read-only.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np  # noqa: TC002

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtest_all import (
    ALL_FILES,
    Dataset,
    _make_model,
    build_entry_candidates,
    fmt,
    load_curated,
    metrics,
    random_set,
    relevant_indices,
    reputation,
    simulate,
)

# label -> (tp, sl, hold, trailing, breakeven, max_open)
CONFIGS = {
    "cur_top": (2.0, 0.2, 120.0, 0.2, None, 16),
    "cur_alt": (2.0, 0.4, 120.0, 0.2, None, 16),
    "cur_bal": (1.0, 0.2, 120.0, 0.2, None, 8),
    "cur_live": (1.0, 0.5, 300.0, 0.2, 1.0, 8),
    "sni_top": (1.0, 0.2, 300.0, None, None, 16),
}

BASE = {"size": 0.05, "fee": 0.0125, "tip": 0.0005, "slip": 0.01, "impact": 0.5}
COOLDOWN = 300.0


def eval_cfg(ds: Dataset, idx_test: np.ndarray, cand: np.ndarray, cfg: tuple) -> dict:
    tp, sl, hold, tr, be, mo = cfg
    model = _make_model(
        BASE["size"],
        BASE["fee"],
        BASE["tip"],
        BASE["slip"],
        BASE["impact"],
        tp,
        sl,
        hold,
    )
    w, loss, net, pnls = simulate(
        ds,
        idx_test,
        cand,
        model,
        trailing=tr,
        breakeven=be,
        max_open=mo,
        cooldown=COOLDOWN,
        runup=None,
    )
    return metrics(w, loss, net, pnls)


def main() -> int:
    ds = Dataset.load([Path(n) for n in ALL_FILES])
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    splits = [0.5, 0.6, 0.7, 0.8]

    for frac in splits:
        cut = int(len(ds.order) * frac)
        split_ts = ds.ts[ds.order[cut]]
        print("\n" + "=" * 72)
        print(
            f"TRAIN {frac:.0%} / TEST {1 - frac:.0%}  (test records "
            f"{len(ds.order) - cut})"
        )
        for fam in ("curated", "universe", "sniper"):
            if fam == "curated":
                proven = curated
            elif fam == "universe":
                proven = reputation(ds, cut, 100, 0.0)
            else:
                proven = None
            cand = build_entry_candidates(ds, proven)
            idx = relevant_indices(ds, cand)
            idx_test = idx[ds.ts[idx] >= split_ts]
            print(f"-- {fam} (proven={len(proven) if proven else 'any'}) --")
            for label, cfg in CONFIGS.items():
                if fam == "sniper" and not label.startswith("sni"):
                    continue
                if fam != "sniper" and label.startswith("sni"):
                    continue
                m = eval_cfg(ds, idx_test, cand, cfg)
                print("  " + fmt(label, m))
            if proven:
                best = CONFIGS["cur_top" if fam == "curated" else "cur_bal"]
                rnd = random_set(ds, len(proven))
                rc = build_entry_candidates(ds, rnd)
                ridx = relevant_indices(ds, rc)
                ridx_test = ridx[ds.ts[ridx] >= split_ts]
                rm = eval_cfg(ds, ridx_test, rc, best)
                print("  " + fmt("RANDOM@cur", rm))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
