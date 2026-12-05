#!/usr/bin/env python3
"""Replay the new upgrade modules over a recorded Mako JSONL file.

Reads the same rec_*.jsonl exports the other backtests use and, per mint, runs
the buyer-pattern rug signals (A), the speed fingerprint (B), the order-flow
exit decision (C) and the standard indicators (D). It prints aggregate stats so
a change can be checked against real recorded flow. No funds move; it only
replays recorded prices.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from trading.buyer_patterns import analyze_buyer_patterns, rug_reason
from trading.coin_classify import classify
from trading.flow_exit import SELL_ALL, FlowSnapshot, evaluate
from trading.indicators import drawdown_from_peak, rsi

FLOW_WINDOW_S = 10.0
FLOW_THRESHOLD_SOL = 20.0
MIN_BUYS_FOR_RUG = 5
MIN_PRICES_FOR_RSI = 15
RSI_PERIOD = 14


def _ts(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _parse(raw: str) -> tuple[str, float, float, dict] | None:
    try:
        record = json.loads(raw)
    except json.JSONDecodeError:
        return None
    event = record.get("event")
    if not isinstance(event, dict):
        return None
    mint = event.get("mint")
    ts = _ts(event.get("timestamp"))
    price = event.get("price")
    if not isinstance(mint, str) or ts is None or not isinstance(price, (int, float)):
        return None
    if price <= 0:
        return None
    return mint, ts, float(price), event


def _load(path: Path) -> tuple[dict[str, dict[str, list]], set[str]]:
    mints: dict[str, dict[str, list]] = defaultdict(
        lambda: {"buys": [], "sells": [], "prices": []}
    )
    wallets: set[str] = set()
    last_reserves: dict[str, float] = {}
    with path.open("r", encoding="utf-8") as f:
        for raw in f:
            parsed = _parse(raw.strip())
            if parsed is None:
                continue
            mint, ts, price, event = parsed
            user = event.get("user")
            side = event.get("txType")
            if isinstance(user, str) and user:
                wallets.add(user)
            bucket = mints[mint]
            bucket["prices"].append((ts, price))

            sol = _trade_sol(event, mint, last_reserves)
            if sol is None:
                continue
            wallet = user if isinstance(user, str) else ""
            if side == "buy":
                bucket["buys"].append((ts, sol, wallet))
            elif side == "sell":
                bucket["sells"].append((ts, sol, wallet))
    return mints, wallets


def _trade_sol(event: dict, mint: str, last_reserves: dict[str, float]) -> float | None:
    """SOL amount of a trade: ``quote_amount`` when present, else the reserves delta."""
    sol = event.get("quote_amount")
    reserves = event.get("real_sol_reserves")
    if isinstance(sol, (int, float)):
        result = float(sol)
    elif isinstance(reserves, (int, float)) and mint in last_reserves:
        result = abs(reserves - last_reserves[mint]) / 1e9
    else:
        result = None
    if isinstance(reserves, (int, float)):
        last_reserves[mint] = float(reserves)
    return result


def _time_to_flow(buys: list[tuple[float, float, str]]) -> float | None:
    start = buys[0][0]
    cumulative = 0.0
    for ts, sol, _ in buys:
        cumulative += sol
        if cumulative >= FLOW_THRESHOLD_SOL:
            return ts - start
    return None


def _flow_dump(buys: list, sells: list, prices: list[float]) -> bool | None:
    if not buys or not sells or not prices:
        return None
    all_trades = buys + sells
    last_ts = max(ts for ts, _, _ in all_trades)
    first_ts = min(ts for ts, _, _ in all_trades)
    win_buys = [
        (ts, sol, user) for ts, sol, user in buys if last_ts - ts <= FLOW_WINDOW_S
    ]
    win_sells = [
        (ts, sol, user) for ts, sol, user in sells if last_ts - ts <= FLOW_WINDOW_S
    ]
    curve_sol = sum(sol for _, sol, _ in buys)
    first_price = prices[0]
    snapshot = FlowSnapshot(
        net_flow_sol=sum(sol for _, sol, _ in win_buys)
        - sum(sol for _, sol, _ in win_sells),
        largest_sell_sol=max((sol for _, sol, _ in win_sells), default=0.0),
        curve_sol=curve_sol,
        buy_count=len(win_buys),
        unique_buyers=len({user for _, _, user in win_buys if user}),
    )
    multiplier = prices[-1] / first_price if first_price > 0 else 1.0
    decision = evaluate(snapshot, multiplier=multiplier, elapsed_s=last_ts - first_ts)
    return decision.action == SELL_ALL


def _indicator_stats(prices: list[float]) -> tuple[float | None, float | None]:
    if len(prices) < MIN_PRICES_FOR_RSI:
        return None, None
    worst = 0.0
    peak = prices[0]
    for price in prices:
        peak = max(peak, price)
        dd = drawdown_from_peak(peak, price)
        if dd is not None:
            worst = max(worst, dd)
    return rsi(prices, RSI_PERIOD), worst


def _mint_contrib(
    bucket: dict[str, list], wallets: set[str]
) -> tuple[
    tuple[bool, bool] | None, str | None, bool | None, float | None, float | None
]:
    buys = bucket["buys"]
    prices = [p for _, p in sorted(bucket["prices"])]
    rug: tuple[bool, bool] | None = None
    coin_type: str | None = None
    if buys:
        signals = analyze_buyer_patterns(buys, known_wallets=wallets)
        rug = (signals.buy_count >= MIN_BUYS_FOR_RUG, rug_reason(signals) is not None)
        coin_type = classify(_time_to_flow(buys)).coin_type.value
    dump = _flow_dump(buys, bucket["sells"], prices)
    rsi_value, drawdown = _indicator_stats(prices)
    return rug, coin_type, dump, rsi_value, drawdown


@dataclass
class _Stats:
    rug_judged: int = 0
    rug_flagged: int = 0
    type_counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    flow_judged: int = 0
    flow_dumps: int = 0
    rsi_values: list[float] = field(default_factory=list)
    drawdowns: list[float] = field(default_factory=list)


def _report(path: Path, mints: int, wallets: int, stats: _Stats) -> None:
    print(f"file: {path}")
    print(f"mints: {mints}  wallets seen: {wallets}")
    print("\nA. buyer-pattern rug signals")
    print(
        f"   judged (>={MIN_BUYS_FOR_RUG} buys): {stats.rug_judged}  "
        f"flagged: {stats.rug_flagged}"
    )
    print("\nB. speed fingerprint")
    for name in ("ROCKET", "BUILDER", "GRINDER", "SLOW_BURNER", "UNKNOWN"):
        print(f"   {name:>11}: {stats.type_counts.get(name, 0)}")
    print("\nC. order-flow exit decision (at last trade)")
    print(f"   judged: {stats.flow_judged}  would dump: {stats.flow_dumps}")
    print("\nD. indicators")
    if stats.rsi_values:
        avg_rsi = sum(stats.rsi_values) / len(stats.rsi_values)
        print(
            f"   final RSI({RSI_PERIOD}): n={len(stats.rsi_values)} avg={avg_rsi:.1f}"
        )
    if stats.drawdowns:
        avg_dd = sum(stats.drawdowns) / len(stats.drawdowns)
        print(f"   max drawdown: n={len(stats.drawdowns)} avg={avg_dd:.1%}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Replay upgrade modules over Mako JSONL"
    )
    parser.add_argument("path", nargs="?", default="rec_bitquery_sample.jsonl")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.is_file():
        print(f"file not found: {path}")
        return 1

    mints, wallets = _load(path)
    stats = _Stats()
    for bucket in mints.values():
        rug, coin_type, dump, rsi_value, drawdown = _mint_contrib(bucket, wallets)
        if rug is not None and rug[0]:
            stats.rug_judged += 1
            stats.rug_flagged += rug[1]
        if coin_type is not None:
            stats.type_counts[coin_type] += 1
        if dump is not None:
            stats.flow_judged += 1
            stats.flow_dumps += dump
        if rsi_value is not None:
            stats.rsi_values.append(rsi_value)
        if drawdown is not None:
            stats.drawdowns.append(drawdown)

    _report(path, len(mints), len(wallets), stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
