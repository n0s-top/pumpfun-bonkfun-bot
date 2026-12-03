#!/usr/bin/env python3
"""Per-wallet copy-performance report + prune for the SMW list.

For every wallet in bots/smart_money_wallets.txt, simulate its first buy of each
coin under the current winning exit config (TP200/SL20/hold120/trail20, min_liq
1.0) over ALL recorded data, then report trades, win rate, net and net after
removing the best trade, and how recently the wallet was last seen.

--apply rewrites the file, commenting out ("# [pruned] ...") wallets that are
dead (no first-buy within --max-age-hours of the tape end), unused (0 trades),
low win rate (< --min-win), or non-positive after best-trade removal
(--min-no-best). A .bak backup is written first. Read-only without --apply.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtest_all import (
    ALL_FILES,
    Dataset,
    _make_model,
    load_curated,
)

from trading.smart_money_history import (
    copy_entry_fill,
    copy_exit_thresholds,
    copy_trade_pnl,
)

TP, SL, HOLD, TRAIL, MIN_LIQ = 2.0, 0.2, 120.0, 0.2, 1.0
FEE, TIP, SLIP, IMPACT, SIZE = 0.0125, 0.0005, 0.01, 0.5, 0.05


def analyze(ds: Dataset, wallets: list[str]) -> dict:  # noqa: C901, PLR0912, PLR0915
    model = _make_model(SIZE, FEE, TIP, SLIP, IMPACT, TP, SL, HOLD)
    # mint -> positions (into ds arrays) in time order
    by_mint: dict[int, list[int]] = defaultdict(list)
    for pos in ds.order:
        by_mint[int(ds.mint[pos])].append(int(pos))

    stats = {
        w: {"n": 0, "wins": 0, "net": 0.0, "pnls": [], "last": 0.0} for w in wallets
    }

    # first buy per (wallet, mint)
    seen: set[tuple[int, int]] = set()
    for pos in ds.order:
        if not ds.is_buy[pos]:
            continue
        if float(ds.reserves[pos]) < MIN_LIQ:
            continue
        uid = int(ds.user[pos])
        w = ds.users[uid]
        if w not in stats:
            continue
        m = int(ds.mint[pos])
        if (uid, m) in seen:
            continue
        seen.add((uid, m))
        st = stats[w]
        t = float(ds.ts[pos])
        st["last"] = max(st["last"], t)
        pr = float(ds.price[pos])
        fill = copy_entry_fill(pr, model)
        tp_p, sl_p = copy_exit_thresholds(fill, model)
        path = by_mint[m]
        # find entry position within path
        start = None
        for k, p in enumerate(path):
            if p == pos:
                start = k
                break
        if start is None:
            continue
        exit_price = None
        peak = pr
        for p in path[start + 1 :]:
            q = float(ds.price[p])
            peak = max(peak, q)
            eff = max(sl_p, peak * (1 - TRAIL)) if TRAIL is not None else sl_p
            tp_hit = q >= tp_p
            sl_hit = q <= eff
            age = (float(ds.ts[p]) - t) >= HOLD if np.isfinite(ds.ts[p]) else True
            if tp_hit or sl_hit or age:
                exit_price = q
                break
        if exit_price is None:
            if start + 1 < len(path):
                exit_price = float(ds.price[path[-1]])
            else:
                continue
        pnl = copy_trade_pnl(fill, exit_price, model)
        st["n"] += 1
        st["net"] += pnl
        st["pnls"].append(pnl)
        if pnl > 0:
            st["wins"] += 1
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-age-hours", type=float, default=6.0)
    ap.add_argument("--min-trades", type=int, default=3)
    ap.add_argument("--min-win", type=float, default=25.0)
    ap.add_argument("--min-no-best", type=float, default=0.0)
    ap.add_argument("--wallets-file", default="bots/smart_money_wallets.txt")
    args = ap.parse_args()

    ds = Dataset.load([Path(n) for n in ALL_FILES])
    wallets = load_curated(Path(args.wallets_file))
    print(f"wallets in file: {len(wallets)}  records: {len(ds.order)}")
    stats = analyze(ds, list(wallets))

    tape_end = float(np.nanmax(ds.ts))

    rows = []
    for w, s in stats.items():
        best = max(s["pnls"]) if s["pnls"] else 0.0
        no_best = s["net"] - best
        win = (s["wins"] / s["n"] * 100) if s["n"] else 0.0
        age_h = (tape_end - s["last"]) / 3600.0 if s["last"] else float("inf")
        pruned = (
            s["n"] < args.min_trades
            or win < args.min_win
            or no_best < args.min_no_best
            or age_h > args.max_age_hours
        )
        rows.append((w, s["n"], win, s["net"], no_best, age_h, pruned))

    rows.sort(key=lambda r: (r[6], -(r[3])))
    print(
        f"\n{'wallet':<46}{'n':>4}{'win%':>7}{'net':>10}{'noBest':>10}"
        f"{'ageH':>7}  keep?"
    )
    for w, n, win, net, no_best, age_h, pruned in rows:
        age_s = "inf" if age_h == float("inf") else f"{age_h:.1f}"
        print(
            f"{w:<46}{n:>4}{win:>6.1f}{net:>+10.4f}{no_best:>+10.4f}"
            f"{age_s:>7}  {'DROP' if pruned else 'keep'}"
        )

    keep = [r for r in rows if not r[6]]
    drop = [r for r in rows if r[6]]
    print(f"\nkeep={len(keep)} drop={len(drop)}")

    if args.apply:
        path = Path(args.wallets_file)
        path.with_suffix(path.suffix + ".bak").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        drop_set = {r[0] for r in drop}
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and s in drop_set:
                out.append(f"# [pruned {datetime.now():%Y-%m-%d}] {line}")
            else:
                out.append(line)
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
        print(f"applied -> {path} (backup .bak)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
