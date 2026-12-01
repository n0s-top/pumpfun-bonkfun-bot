"""Offline filter analysis for pump.fun Mako JSONL records.

No RPC, wallet or funds are used.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def timestamp(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def trades(path: Path) -> dict[str, list[tuple[datetime | None, float, str]]]:
    grouped: dict[str, list[tuple[datetime | None, float, str]]] = defaultdict(list)
    with path.open("r", encoding="utf-8") as handle:
        for raw in handle:
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if record.get("type") != "token_trade":
                continue
            event = record.get("event", {})
            mint = str(event.get("mint", "")).strip().rstrip(".,;")
            price = event.get("price")
            side = event.get("txType")
            if not mint or not isinstance(price, (int, float)) or price <= 0:
                continue
            if side not in ("buy", "sell"):
                continue
            grouped[mint].append(
                (timestamp(event.get("timestamp")), float(price), side)
            )
    return grouped


def summarize(path: Path, tp: float, sl: float, hold_seconds: float) -> list[dict]:
    rows: list[dict] = []
    fee = 0.0125
    slippage = 0.005
    tip = 0.00001
    for mint, stream in trades(path).items():
        stream = [row for row in stream if row[0] is not None]
        if not stream:
            continue
        stream.sort(key=lambda row: row[0])
        entry_row = next((row for row in stream if row[2] == "buy"), None)
        if entry_row is None:
            continue
        entry_time, entry_price, _ = entry_row
        entry = entry_price * (1 + slippage)
        in_window = [
            row
            for row in stream
            if 0 <= (row[0] - entry_time).total_seconds() <= hold_seconds
        ]
        if len(in_window) < 2:
            continue
        buys = sum(row[2] == "buy" for row in in_window)
        sells = sum(row[2] == "sell" for row in in_window)
        ratio = buys / (buys + sells) if buys + sells else 0.0
        first3 = in_window[:3]
        momentum3 = max(row[1] for row in first3) / entry - 1
        momentum10 = max(row[1] for row in in_window[:10]) / entry - 1
        final_price = in_window[-1][1]
        pnl = None
        for _, price, _ in in_window[1:]:
            if price >= entry * (1 + tp):
                pnl = (
                    (entry * (1 + tp) * (1 - slippage)) * (1 - fee)
                    - entry * (1 + fee)
                    - 2 * tip
                )
                break
            if price <= entry * (1 - sl):
                pnl = (price * (1 - slippage)) * (1 - fee) - entry * (1 + fee) - 2 * tip
                break
        if pnl is None:
            pnl = (
                (final_price * (1 - slippage)) * (1 - fee) - entry * (1 + fee) - 2 * tip
            )
        rows.append(
            {
                "mint": mint,
                "count": len(in_window),
                "buys": buys,
                "sells": sells,
                "ratio": ratio,
                "momentum3": momentum3,
                "momentum10": momentum10,
                "pnl": pnl,
            }
        )
    return rows


def report(
    rows: list[dict],
    name: str,
    minimum_count: int,
    minimum_ratio: float,
    minimum_momentum: float,
) -> None:
    filtered = [
        row
        for row in rows
        if row["count"] >= minimum_count
        and row["ratio"] >= minimum_ratio
        and row["momentum10"] >= minimum_momentum
    ]
    net = sum(row["pnl"] for row in filtered)
    wins = sum(row["pnl"] > 0 for row in filtered)
    total = len(filtered)
    print(
        f"{name} count>= {minimum_count} ratio>= {minimum_ratio:.2f} "
        f"mom10>= {minimum_momentum:.2f}: trades={total} wins={wins} "
        f"win_rate={wins / total * 100 if total else 0:.2f}% net={net:.8f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("train")
    parser.add_argument("test")
    args = parser.parse_args()
    for tp in (0.3, 0.5, 1.0):
        train = summarize(Path(args.train), tp, 0.5, 60)
        test = summarize(Path(args.test), tp, 0.5, 60)
        print(f"TP={tp:.1f}")
        for count in (3, 5, 10):
            for ratio in (0.55, 0.65, 0.75):
                for momentum in (0.0, 0.05, 0.10):
                    report(train, "train", count, ratio, momentum)
                    report(test, "test ", count, ratio, momentum)
                    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
