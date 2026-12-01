"""Alpha research harness for pump.fun Mako JSONL exports.

A plain TP/SL sniper has no edge after latency and fees. This harness asks the
quant question instead: is there a *predictive* signal, visible at entry, that
separates tokens that go on to pump from those that fade? It

  1. splits records chronologically into a train and a test window,
  2. measures, on train only, how well each entry-observable feature predicts a
     forward move (hit +tp within the hold window),
  3. keeps the feature/threshold with the best train win-rate lift, then
  4. reports that rule's win rate and net PnL (fees + tip + slippage + impact)
     on the untouched test window, with and without its best trade.

A rule only counts as alpha if the test result survives the best-trade removal.
No funds move; it only replays recorded prices.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from solders.pubkey import Pubkey

DEFAULT_FEE = 0.0125
_AVG_SECONDS = 3.0


def normalize_mint(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def iter_records(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


@dataclass
class Observation:
    """One entry candidate with its entry-observable features and forward outcome."""

    mint: str
    entry_price: float
    entry_index: int
    trades_first_10s: int = 0
    price_slope_10s: float = 0.0
    entry_delay_s: float = 0.0
    hit_tp: bool = False
    forward_return: float = 0.0


def build_observations(
    path: Path,
    tp: float,
    hold_seconds: float,
    max_lines: int | None = None,
) -> list[Observation]:
    """Replay the file once, recording each first-buy entry and its forward path.

    Features are computed only from trades seen at or before entry plus the first
    ~10 s of the token's life, so no future information leaks into the signal.
    """
    obs: list[Observation] = []
    seen: set[str] = set()
    # Per-mint rolling state for feature computation.
    first_index: dict[str, int] = {}
    first_price: dict[str, float] = {}
    trades_10s: dict[str, int] = {}
    slope_10s: dict[str, float] = {}
    lines = 0
    index = 0

    for rec in iter_records(path):
        lines += 1
        if max_lines is not None and lines > max_lines:
            break
        if rec.get("type") != "token_trade":
            continue
        ev = rec.get("event", {})
        mint = normalize_mint(ev.get("mint"))
        price = ev.get("price")
        tx_type = ev.get("txType")
        if not mint or price in (None, 0) or not tx_type:
            continue
        index += 1

        if mint not in first_index:
            first_index[mint] = index
            first_price[mint] = price
            trades_10s[mint] = 1
            slope_10s[mint] = 0.0
        else:
            age = (index - first_index[mint]) * _AVG_SECONDS
            if age <= 10.0:
                trades_10s[mint] += 1
                # Slope of price vs trade index within the first 10 s.
                n = trades_10s[mint]
                slope_10s[mint] = (price - first_price[mint]) / max(n - 1, 1)

        if tx_type != "buy" or mint in seen:
            continue
        seen.add(mint)
        obs.append(
            Observation(
                mint=mint,
                entry_price=price,
                entry_index=index,
                trades_first_10s=trades_10s[mint],
                price_slope_10s=slope_10s[mint],
                entry_delay_s=(index - first_index[mint]) * _AVG_SECONDS,
            )
        )

    _fill_forward(obs, path, tp, hold_seconds)
    return obs


def _fill_forward(
    obs: list[Observation], path: Path, tp: float, hold_seconds: float
) -> None:
    """Second pass: for each entry, walk forward and mark hit_tp / forward_return."""
    by_mint: dict[str, list[Observation]] = {}
    for o in obs:
        by_mint.setdefault(o.mint, []).append(o)
    target: dict[str, float] = {o.mint: o.entry_price * (1 + tp) for o in obs}

    lines = 0
    index = 0
    last_price: dict[str, float] = {}
    for rec in iter_records(path):
        lines += 1
        if rec.get("type") != "token_trade":
            continue
        ev = rec.get("event", {})
        mint = normalize_mint(ev.get("mint"))
        price = ev.get("price")
        if not mint or price in (None, 0):
            continue
        index += 1
        last_price[mint] = price
        for o in by_mint.get(mint, []):
            if o.entry_index >= index:
                continue
            age = (index - o.entry_index) * _AVG_SECONDS
            if price >= target[mint]:
                o.hit_tp = True
            if age <= hold_seconds:
                o.forward_return = price / o.entry_price - 1

    for o in obs:
        if o.forward_return == 0.0 and o.mint in last_price:
            o.forward_return = last_price[o.mint] / o.entry_price - 1


def _lift(observations: list[Observation], predicate) -> tuple[int, float]:
    """Return (count, win rate) of observations matching `predicate` (hit_tp)."""
    subset = [o for o in observations if predicate(o)]
    if not subset:
        return 0, 0.0
    wins = sum(1 for o in subset if o.hit_tp)
    return len(subset), wins / len(subset) * 100


def _net_pnl(
    observations: list[Observation],
    predicate,
    size_sol: float,
    fee: float,
    tip_sol: float,
    slippage: float,
    impact_per_sol: float,
) -> tuple[int, int, float, list[float]]:
    """Replay entries matching `predicate` with full costs; return wins,losses,net,pnls."""
    impact = impact_per_sol * size_sol
    wins = losses = 0
    net = 0.0
    pnls: list[float] = []
    for o in observations:
        if not predicate(o):
            continue
        fill = o.entry_price * (1 + slippage + impact)
        tokens = size_sol / fill
        spent = size_sol * (1 + fee) + tip_sol
        exit_price = o.entry_price * (1 + o.forward_return)
        proceeds = tokens * exit_price * (1 - fee) * (1 - slippage - impact) - tip_sol
        pnl = proceeds - spent
        net += pnl
        pnls.append(pnl)
        if pnl > 0:
            wins += 1
        else:
            losses += 1
    return wins, losses, net, pnls


def _without_best(net: float, pnls: list[float]) -> float:
    if not pnls:
        return net
    return net - max(pnls)


FEATURES = {
    "trades_first_10s>=N": lambda n: lambda o: o.trades_first_10s >= n,
    "price_slope_10s>0": lambda _n: lambda o: o.price_slope_10s > 0,
    "entry_delay_s<=N": lambda n: lambda o: o.entry_delay_s <= n * _AVG_SECONDS,
}


def main() -> int:
    ap = argparse.ArgumentParser(description="Alpha research on mako JSONL")
    ap.add_argument("path")
    ap.add_argument("--tp", type=float, default=1.0)
    ap.add_argument("--hold-seconds", type=float, default=120.0)
    ap.add_argument("--train-frac", type=float, default=0.7)
    ap.add_argument("--size", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--tip", type=float, default=0.0005)
    ap.add_argument("--slippage", type=float, default=0.01)
    ap.add_argument("--impact", type=float, default=0.5)
    ap.add_argument("--max-lines", type=int, default=None)
    args = ap.parse_args()

    path = Path(args.path)
    obs = build_observations(path, args.tp, args.hold_seconds, args.max_lines)
    if not obs:
        print("no entries")
        return 1
    cut = int(len(obs) * args.train_frac)
    train, test = obs[:cut], obs[cut:]
    base_train = _lift(train, lambda _o: True)[1]
    base_test = _lift(test, lambda _o: True)[1]
    print(f"entries={len(obs)} train={len(train)} test={len(test)}")
    print(f"baseline win  train={base_train:.2f}%  test={base_test:.2f}%")

    best = None
    for name, make in FEATURES.items():
        for n in (1, 2, 3, 5, 10):
            pred = make(n)
            cnt, wr = _lift(train, pred)
            if cnt < 30:
                continue
            lift = wr - base_train
            if best is None or lift > best[0]:
                best = (lift, name, n, pred, cnt, wr)
    if best is None:
        print("no feature cleared the 30-sample train floor")
        return 0

    lift, name, n, pred, cnt, wr = best
    label = name.replace("N", str(n))
    print(
        f"best train rule: {label}  train_n={cnt} train_win={wr:.2f}% lift={lift:+.2f}pp"
    )
    tcnt, twr = _lift(test, pred)
    print(f"  test: n={tcnt} win={twr:.2f}% (baseline {base_test:.2f}%)")
    w, l, net, pnls = _net_pnl(
        test, pred, args.size, args.fee, args.tip, args.slippage, args.impact
    )
    print(
        f"  test net={net:.6f} SOL  wins={w} losses={l}  without_best={_without_best(net, pnls):.6f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
