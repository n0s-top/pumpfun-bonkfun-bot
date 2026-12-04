#!/usr/bin/env python3
"""Comprehensive, memory-efficient backtest over ALL recorded data.

Ingests every ``rec_*.jsonl`` trade stream (deduped by signature) into compact
numpy arrays, sorts the merged timeline, then runs three strategy families over
a parameter grid on a held-out (out-of-sample) test window:

  * ``sniper``  - copy the first buyer of every coin (naive sniping).
  * ``curated`` - copy the first buy of each coin by a hand-picked wallet
                  (bots/smart_money_wallets.txt).
  * ``universe``- copy the first buy of each coin by the top self-ranked
                  wallets mined from the train window (reputation).
  * ``random``  - same-size random wallet set, the baseline alpha must beat.

Every fill is charged the full cost stack (venue fee + tip + slippage +
constant-product impact) via the project's own ``trading.smart_money_history``
model, so results are net, not the gross a chart-price fill would show. The
metric that decides "best" is net SOL on the test window *after removing the
single best trade* - a strategy that only works with its best coin has no edge.

Read-only: replays recorded prices, moves no funds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from array import array
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trading.smart_money_history import (
    CopyModel,
    copy_entry_fill,
    copy_exit_thresholds,
    copy_trade_pnl,
)

LAMPORTS = 1_000_000_000.0
WIN_RESERVE_SOL = 80.0
DEFAULT_FEE = 0.0125

ALL_FILES = [
    "rec_free.jsonl",
    "rec_free_live.jsonl",
    "rec_overnight_20261202.jsonl",
    "rec_sm_backtest.jsonl",
    "rec_sm_test.jsonl",
    "rec_bitquery_sample.jsonl",
]


def _sig_hash(sig: str) -> int:
    return int.from_bytes(hashlib.blake2b(sig.encode(), digest_size=8).digest(), "big")


def _parse_ts(value: object) -> float:
    if not isinstance(value, str) or not value:
        return float("inf")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if parsed.tzinfo is None:
        return float("inf")
    ts = parsed.timestamp()
    return ts if np.isfinite(ts) else float("inf")


class Dataset:
    """Compact columnar store of the merged, deduped, time-sorted trade tape."""

    def __init__(self) -> None:
        self.mint: np.ndarray
        self.user: np.ndarray
        self.price: np.ndarray
        self.is_buy: np.ndarray
        self.ts: np.ndarray
        self.reserves: np.ndarray
        self.order: np.ndarray
        self.mints: list[str] = []
        self.users: list[str] = []

    @classmethod
    def load(cls, paths: list[Path], *, dedup: bool = True) -> Dataset:  # noqa: C901, PLR0912, PLR0915
        ds = cls()
        mint_ids: dict[str, int] = {}
        user_ids: dict[str, int] = {}
        m_idx = array("i")
        u_idx = array("i")
        price = array("d")
        is_buy = array("b")
        ts = array("d")
        reserves = array("d")
        seen: set[int] = set()
        rows = kept = 0
        t0 = time.time()

        for path in paths:
            if not path.is_file():
                continue
            with path.open("r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line:
                        continue
                    rows += 1
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("type") != "token_trade":
                        continue
                    ev = rec.get("event", {})
                    mint = ev.get("mint")
                    user = ev.get("user")
                    pr = ev.get("price")
                    if not isinstance(mint, str) or not isinstance(user, str):
                        continue
                    try:
                        pr = float(pr)
                    except (TypeError, ValueError):
                        continue
                    if pr <= 0 or not np.isfinite(pr):
                        continue
                    sig = ev.get("signature")
                    if dedup and isinstance(sig, str) and sig:
                        h = _sig_hash(sig)
                        if h in seen:
                            continue
                        seen.add(h)
                    mid = mint_ids.get(mint)
                    if mid is None:
                        mid = len(ds.mints)
                        mint_ids[mint] = mid
                        ds.mints.append(mint)
                    uid = user_ids.get(user)
                    if uid is None:
                        uid = len(ds.users)
                        user_ids[user] = uid
                        ds.users.append(user)
                    m_idx.append(mid)
                    u_idx.append(uid)
                    price.append(pr)
                    is_buy.append(1 if ev.get("txType") == "buy" else 0)
                    ts.append(_parse_ts(ev.get("timestamp")))
                    try:
                        reserves.append(
                            float(ev.get("real_sol_reserves", 0)) / LAMPORTS
                        )
                    except (TypeError, ValueError):
                        reserves.append(0.0)
                    kept += 1
            print(
                f"  loaded {path.name}: rows={rows} kept={kept} "
                f"({time.time() - t0:.1f}s)",
                flush=True,
            )

        ds.mint = np.frombuffer(m_idx, dtype=np.int32)
        ds.user = np.frombuffer(u_idx, dtype=np.int32)
        ds.price = np.frombuffer(price, dtype=np.float64)
        ds.is_buy = np.frombuffer(is_buy, dtype=np.int8)
        ds.ts = np.frombuffer(ts, dtype=np.float64)
        ds.reserves = np.frombuffer(reserves, dtype=np.float64)

        # Stable chronological sort. Records with no timestamp (inf) go last.
        ds.order = np.argsort(ds.ts, kind="stable")
        print(
            f"  total kept={kept} unique_mints={len(ds.mints)} "
            f"unique_users={len(ds.users)}",
            flush=True,
        )
        return ds


def build_entry_candidates(ds: Dataset, proven: set[str] | None) -> np.ndarray:
    """Boolean per record: is this the first qualifying buy of its mint.

    ``proven=None`` -> sniper (first buyer of every coin). Otherwise only buys
    by a wallet in ``proven`` count, first such buy per mint.
    """
    n = len(ds.mint)
    cand = np.zeros(n, dtype=bool)
    seen_mint: set[int] = set()
    proven_ids: set[int] | None = None
    if proven is not None:
        proven_ids = {i for i, w in enumerate(ds.users) if w in proven}
    for i in ds.order:
        if not ds.is_buy[i]:
            continue
        if proven_ids is not None and int(ds.user[i]) not in proven_ids:
            continue
        m = int(ds.mint[i])
        if m in seen_mint:
            continue
        seen_mint.add(m)
        cand[i] = True
    return cand


def relevant_indices(ds: Dataset, cand: np.ndarray) -> np.ndarray:
    """Indices (in time order) of records whose mint is ever entered."""
    entered_mints = {int(m) for m in ds.mint[cand]}
    mask = np.fromiter(
        (int(m) in entered_mints for m in ds.mint), dtype=bool, count=len(ds.mint)
    )
    return ds.order[mask]


def _make_model(  # noqa: PLR0913, PLR0917
    size: float,
    fee: float,
    tip: float,
    buy_slip: float,
    sell_slip: float,
    impact: float,
    network_fee: float,
    buy_priority_fee: float,
    sell_priority_fee: float,
    tp: float,
    sl: float,
    hold: float,
) -> CopyModel:
    return CopyModel(
        size_sol=size,
        fee=fee,
        tip_sol=tip,
        buy_slippage=buy_slip,
        sell_slippage=sell_slip,
        impact_per_sol=impact,
        take_profit=tp,
        stop_loss=sl,
        hold_seconds=hold,
        network_fee_sol=network_fee,
        buy_priority_fee_sol=buy_priority_fee,
        sell_priority_fee_sol=sell_priority_fee,
    )


def simulate(  # noqa: C901, PLR0912, PLR0915, PLR0913
    ds: Dataset,
    idx: np.ndarray,
    cand: np.ndarray,
    model: CopyModel,
    *,
    trailing: float | None,
    breakeven: float | None,
    max_open: int,
    cooldown: float,
    runup: float | None,
    min_liq: float = 0.0,
) -> tuple[int, int, float, list[float]]:
    """Replay the tape over ``idx`` (time order) with one exit config."""
    entered: set[int] = set()
    by_mint: dict[int, list[dict]] = {}
    first_price: dict[int, float] = {}
    last_copy: dict[int, float] = {}
    open_count = 0
    wins = losses = 0
    net = 0.0
    pnls: list[float] = []

    for i in idx:
        m = int(ds.mint[i])
        pr = float(ds.price[i])
        t = float(ds.ts[i])

        plist = by_mint.get(m)
        if plist:
            still: list[dict] = []
            for pos in plist:
                pos["peak"] = max(pos["peak"], pr)
                pos["last"] = pr
                eff = pos["sl"]
                if (
                    breakeven is not None
                    and not pos["be"]
                    and pr >= pos["fill"] * (1 + breakeven)
                ):
                    eff = pos["fill"]
                    pos["be"] = True
                if trailing is not None:
                    tsl = pos["peak"] * (1 - trailing)
                    eff = max(eff, tsl)
                tp_hit = pr >= pos["tp"]
                sl_hit = pr <= eff
                age = (
                    (t - pos["ts"] >= model.hold_seconds)
                    if np.isfinite(pos["ts"]) and np.isfinite(t)
                    else True
                )
                if tp_hit or sl_hit or age:
                    exitp = pr if (tp_hit or sl_hit) else pos["last"]
                    pnl = copy_trade_pnl(pos["fill"], exitp, model)
                    net += pnl
                    pnls.append(pnl)
                    open_count -= 1
                    if pnl > 0:
                        wins += 1
                    else:
                        losses += 1
                else:
                    still.append(pos)
            if still:
                by_mint[m] = still
            else:
                del by_mint[m]

        if not cand[i] or m in entered:
            continue
        if min_liq > 0 and float(ds.reserves[i]) < min_liq:
            continue
        if runup is not None:
            ref = first_price.get(m)
            if ref is None:
                ref = pr
                first_price[m] = pr
            if pr > ref * (1 + runup):
                continue
        if cooldown > 0 and np.isfinite(t):
            last = last_copy.get(int(ds.user[i]))
            if last is not None and t - last < cooldown:
                continue
        if open_count >= max_open:
            continue
        fill = copy_entry_fill(pr, model)
        tp_p, sl_p = copy_exit_thresholds(fill, model)
        entered.add(m)
        open_count += 1
        if np.isfinite(t):
            last_copy[int(ds.user[i])] = t
        by_mint.setdefault(m, []).append(
            {
                "fill": fill,
                "tp": tp_p,
                "sl": sl_p,
                "ts": t,
                "peak": pr,
                "last": pr,
                "be": False,
            }
        )

    for plist in by_mint.values():
        for pos in plist:
            if pos["last"] <= 0:
                continue
            pnl = copy_trade_pnl(pos["fill"], pos["last"], model)
            net += pnl
            pnls.append(pnl)
            if pnl > 0:
                wins += 1
            else:
                losses += 1
    return wins, losses, net, pnls


def metrics(wins: int, losses: int, net: float, pnls: list[float]) -> dict:
    closed = wins + losses
    best = max(pnls) if pnls else 0.0
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p <= 0))
    pf = (
        (gross_win / gross_loss)
        if gross_loss > 0
        else (float("inf") if gross_win else 0.0)
    )
    return {
        "n": len(pnls),
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / closed * 100) if closed else 0.0,
        "net": net,
        "net_no_best": net - best,
        "best": best,
        "pf": pf,
        "avg": (net / len(pnls)) if pnls else 0.0,
    }


def reputation(ds: Dataset, cut: int, top: int, min_score: float) -> set[str]:
    """Self-ranked proven wallets from the train window (compact).

    Returns up to ``top`` wallets by score; ``min_score`` only filters, so a
    low/zero value still yields the top set even in a harsh (rug-heavy) window.
    """
    first_buyer: dict[int, int] = {}
    peak: dict[int, float] = {}
    for k in ds.order[:cut]:
        m = int(ds.mint[k])
        r = float(ds.reserves[k])
        if r > peak.get(m, 0.0):
            peak[m] = r
        if ds.is_buy[k] and m not in first_buyer:
            first_buyer[m] = int(ds.user[k])
    judged: dict[int, int] = {}
    wins: dict[int, int] = {}
    for m, u in first_buyer.items():
        judged[u] = judged.get(u, 0) + 1
        if peak.get(m, 0.0) >= WIN_RESERVE_SOL:
            wins[u] = wins.get(u, 0) + 1
    scored: list[tuple[float, int]] = []
    for u, j in judged.items():
        if j < 4:  # noqa: PLR2004
            continue
        wr = wins.get(u, 0) / j * 100.0
        conf = min(j / 12.0, 1.0)
        score = max(0.0, wr * conf)
        if score >= min_score:
            scored.append((score, u))
    scored.sort(reverse=True)
    return {ds.users[u] for _s, u in scored[:top]}


def load_curated(path: Path) -> set[str]:
    out: set[str] = set()
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            out.add(line)
    return out


def random_set(ds: Dataset, size: int) -> set[str]:
    users = ds.users
    if size >= len(users):
        return set(users)
    idx = np.random.default_rng(12345).choice(len(users), size=size, replace=False)
    return {users[int(i)] for i in idx}


def fmt(label: str, m: dict) -> str:
    pf = m["pf"]
    pf_s = "inf" if pf == float("inf") else f"{pf:.2f}"
    return (
        f"{label:<26} n={m['n']:>5} W={m['wins']:>5} L={m['losses']:>5} "
        f"win%={m['win_rate']:>5.1f} net={m['net']:>+10.5f} "
        f"no_best={m['net_no_best']:>+10.5f} pf={pf_s:>5}"
    )


def run_grid(  # noqa: PLR0913, PLR0917
    name: str,
    ds: Dataset,
    idx: np.ndarray,
    cand: np.ndarray,
    grid: list[dict],
    base: dict,
    min_trades: int = 20,
) -> list[tuple[dict, dict]]:
    results = []
    for g in grid:
        model = _make_model(
            base["size"],
            base["fee"],
            base["tip"],
            base["buy_slip"],
            base["sell_slip"],
            base["impact"],
            base["network_fee"],
            base["buy_priority_fee"],
            base["sell_priority_fee"],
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
            cooldown=g["cooldown"],
            runup=g["runup"],
            min_liq=base.get("min_liq", 0.0),
        )
        results.append((metrics(w, loss, net, pnls), g))
    # Refuse to select a config whose apparent edge rests on too few trades.
    ranked = [r for r in results if r[0]["n"] >= min_trades]
    if not ranked:
        print(f"No {name} config reached the {min_trades}-trade minimum")
        return []
    ranked.sort(key=lambda r: r[0]["net_no_best"], reverse=True)
    results.sort(key=lambda r: r[0]["net_no_best"], reverse=True)
    print(f"\n=== {name}: top configs by net_no_best (n>={min_trades}) ===")
    for m, g in ranked[:8]:
        print(
            fmt(
                f"tp{g['tp']} sl{g['sl']} h{g['hold']:.0f} op{g['max_open']}"
                f" tr{g['trailing']} be{g['breakeven']}",
                m,
            )
        )
    return ranked


def main() -> int:  # noqa: PLR0915
    ap = argparse.ArgumentParser(description="Comprehensive all-data backtest")
    ap.add_argument("--files", nargs="*", default=None, help="rec files (default: all)")
    ap.add_argument("--train-frac", type=float, default=0.7)
    ap.add_argument("--top", type=int, default=30, help="proven wallet count")
    ap.add_argument(
        "--min-score",
        type=float,
        default=0.0,
        help="reputation score floor (0 keeps top-N regardless)",
    )
    ap.add_argument(
        "--min-trades",
        type=int,
        default=20,
        help="min closed trades for a config to count as a strategy",
    )
    ap.add_argument("--size", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--tip", type=float, default=0.0005)
    ap.add_argument(
        "--slippage",
        type=float,
        default=None,
        help="legacy symmetric slippage fallback",
    )
    ap.add_argument("--buy-slippage", type=float, default=None)
    ap.add_argument("--sell-slippage", type=float, default=None)
    ap.add_argument("--impact", type=float, default=0.5)
    ap.add_argument("--network-fee", type=float, default=0.000005)
    ap.add_argument("--buy-priority-fee", type=float, default=0.0)
    ap.add_argument("--sell-priority-fee", type=float, default=0.0)
    ap.add_argument("--tp", type=float, default=None)
    ap.add_argument("--stop-loss", type=float, default=None)
    ap.add_argument("--hold-seconds", type=float, default=None)
    ap.add_argument("--trailing-stop", type=float, default=None)
    ap.add_argument("--max-open", type=int, default=None)
    ap.add_argument("--cooldown", type=float, default=None)
    ap.add_argument("--runup", type=float, default=None)
    ap.add_argument("--max-lines", type=int, default=None)
    ap.add_argument(
        "--min-liquidity",
        type=float,
        default=0.0,
        help="skip entries with curve liquidity below this (SOL)",
    )
    ap.add_argument("--quick", action="store_true", help="smaller grid")
    ap.add_argument("--no-dedup", action="store_true")
    args = ap.parse_args()

    names = args.files if args.files else ALL_FILES
    paths = [Path(n) for n in names]
    print(f"Loading {len(paths)} files ...")
    ds = Dataset.load(paths, dedup=not args.no_dedup)
    if args.max_lines:
        ds.order = ds.order[: args.max_lines]
        print(f"limited to {len(ds.order)} records (chronological)")

    cut = int(len(ds.order) * args.train_frac)
    print(f"\nrecords={len(ds.order)} train={cut} test={len(ds.order) - cut}")

    base = {
        "size": args.size,
        "fee": args.fee,
        "tip": args.tip,
        "buy_slip": (
            args.buy_slippage
            if args.buy_slippage is not None
            else args.slippage
            if args.slippage is not None
            else 0.01
        ),
        "sell_slip": (
            args.sell_slippage
            if args.sell_slippage is not None
            else args.slippage
            if args.slippage is not None
            else 0.01
        ),
        "impact": args.impact,
        "network_fee": args.network_fee,
        "buy_priority_fee": args.buy_priority_fee,
        "sell_priority_fee": args.sell_priority_fee,
        "min_liq": args.min_liquidity,
    }

    tp_values = [args.tp] if args.tp is not None else None
    sl_values = [args.stop_loss] if args.stop_loss is not None else None
    hold_values = [args.hold_seconds] if args.hold_seconds is not None else None
    trailing_values = [args.trailing_stop] if args.trailing_stop is not None else None
    open_values = [args.max_open] if args.max_open is not None else None
    runup_values = [args.runup] if args.runup is not None else [None]
    cooldown_value = args.cooldown if args.cooldown is not None else 300.0

    if args.quick:
        default_grid = (0.3, 1.0), (0.2, 0.4), (120.0, 300.0), (None, 0.2), (4, 8)
    else:
        default_grid = (
            (0.3, 0.5, 1.0, 2.0, 3.0),
            (0.2, 0.4),
            (120.0, 300.0),
            (None, 0.2),
            (4, 8, 16),
        )
    tp_values = tp_values or list(default_grid[0])
    sl_values = sl_values or list(default_grid[1])
    hold_values = hold_values or list(default_grid[2])
    trailing_values = trailing_values or list(default_grid[3])
    open_values = open_values or list(default_grid[4])
    if args.quick or any(
        value is not None
        for value in (
            args.tp,
            args.stop_loss,
            args.hold_seconds,
            args.trailing_stop,
            args.max_open,
            args.cooldown,
            args.runup,
        )
    ):
        grid = [
            {
                "tp": tp,
                "sl": sl,
                "hold": h,
                "trailing": tr,
                "breakeven": be,
                "max_open": mo,
                "cooldown": cooldown_value,
                "runup": runup,
            }
            for tp in tp_values
            for sl in sl_values
            for h in hold_values
            for tr in trailing_values
            for be in (None,)
            for mo in open_values
            for runup in runup_values
        ]
    else:
        grid = [
            {
                "tp": tp,
                "sl": sl,
                "hold": h,
                "trailing": tr,
                "breakeven": be,
                "max_open": mo,
                "cooldown": cooldown_value,
                "runup": runup,
            }
            for tp in tp_values
            for sl in sl_values
            for h in hold_values
            for tr in trailing_values
            for be in (None,)
            for mo in open_values
            for runup in runup_values
        ]

    all_results: dict[str, list] = {}
    train_results: dict[str, tuple[dict, dict]] = {}
    split_ts = ds.ts[ds.order[cut]] if cut < len(ds.order) else np.inf

    def run_family(name: str, proven: set[str] | None) -> None:
        print(f"\n########## {name} ##########")
        cand = build_entry_candidates(ds, proven)
        idx = relevant_indices(ds, cand)
        idx_train = idx[ds.ts[idx] < split_ts]
        idx_test = idx[ds.ts[idx] >= split_ts]
        train_grid = run_grid(
            f"{name} train", ds, idx_train, cand, grid, base, args.min_trades
        )
        if not train_grid:
            return
        train_metrics, best_g = train_grid[0]
        train_results[name] = (train_metrics, best_g)
        print(f"\n{name}: selected on train; evaluating once on held-out test")
        test_result = run_grid(
            f"{name} held-out test",
            ds,
            idx_test,
            cand,
            [best_g],
            base,
            min_trades=0,
        )
        all_results[name] = test_result
        # Random baseline at this family's best config (copy families only).
        if proven is not None and test_result:
            rnd = random_set(ds, len(proven))
            rcand = build_entry_candidates(ds, rnd)
            ridx = relevant_indices(ds, rcand)
            ridx_test = ridx[ds.ts[ridx] >= split_ts]
            model = _make_model(
                base["size"],
                base["fee"],
                base["tip"],
                base["buy_slip"],
                base["sell_slip"],
                base["impact"],
                base["network_fee"],
                base["buy_priority_fee"],
                base["sell_priority_fee"],
                best_g["tp"],
                best_g["sl"],
                best_g["hold"],
            )
            w, loss, net, pnls = simulate(
                ds,
                ridx_test,
                rcand,
                model,
                trailing=best_g["trailing"],
                breakeven=best_g["breakeven"],
                max_open=best_g["max_open"],
                cooldown=best_g["cooldown"],
                runup=best_g["runup"],
                min_liq=base.get("min_liq", 0.0),
            )
            print(fmt("RANDOM baseline @best", metrics(w, loss, net, pnls)))

    # Sniper: first buyer of every coin.
    run_family("sniper", None)

    # Curated copy.
    curated = load_curated(Path("bots/smart_money_wallets.txt"))
    if curated:
        print(f"\n(curated wallets: {len(curated)})")
        run_family("curated", curated)

    # Universe (self-ranked) copy.
    proven = reputation(ds, cut, args.top, args.min_score)
    print(f"\n(self-ranked proven wallets: {len(proven)})")
    if proven:
        run_family("universe", proven)

    # Choose the strategy family from training results, then report its held-out
    # result. Never select the winning configuration on the test window.
    print("\n" + "=" * 70)
    print(f"FAMILY RANKING BY TRAIN net_no_best (n>={args.min_trades})")
    ranked_families = sorted(
        (
            (name, train_metrics, best_g, all_results.get(name, [(None, None)])[0][0])
            for name, (train_metrics, best_g) in train_results.items()
            if train_metrics["n"] >= args.min_trades and all_results.get(name)
        ),
        key=lambda row: row[1]["net_no_best"],
        reverse=True,
    )
    for name, train_m, g, test_m in ranked_families[:6]:
        print(
            f"[{name}] train={train_m['net_no_best']:+.5f} "
            + fmt(
                f"test tp{g['tp']} sl{g['sl']} h{g['hold']:.0f} "
                f"op{g['max_open']} tr{g['trailing']}",
                test_m,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
