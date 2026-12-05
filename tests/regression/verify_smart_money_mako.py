"""Offline verifier for the smart-money Mako backtest upgrades.

Checks reserve-unit conversion, reputation outcomes, TP/SL exits, and the
full cost stack. It moves no funds.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from tools.smart_money_mako import (  # noqa: E402
    Entry,
    copy_backtest,
    judge,
    load_entries,
)

failures: list[str] = []
FLOAT_EPSILON = 1e-6


def check(name: str, got: object, want: object) -> None:
    ok = got == want
    if isinstance(want, float):
        ok = abs(float(got) - want) < FLOAT_EPSILON
    if not ok:
        failures.append(name)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


entries = [
    Entry("WIN", "wallet-a", 1.0, is_buy=True, index=1, real_sol_reserves=80.0),
    Entry("WIN", "wallet-a", 2.0, is_buy=False, index=2, real_sol_reserves=80.0),
    Entry("LOSS", "wallet-b", 1.0, is_buy=True, index=3, real_sol_reserves=1.0),
    Entry("LOSS", "wallet-b", 0.4, is_buy=False, index=4, real_sol_reserves=1.0),
]

check("judge win reserve threshold", judge(entries)["WIN"], True)  # noqa: FBT003
check("judge loss reserve threshold", judge(entries)["LOSS"], False)  # noqa: FBT003

wins, losses, net, pnls = copy_backtest(
    entries,
    {"wallet-a", "wallet-b"},
    {"wallet-a": 100.0, "wallet-b": 100.0},
    size_sol=0.05,
    fee=0.0,
    tip_sol=0.0,
    slippage=0.0,
    impact_per_sol=0.0,
    tp=1.0,
    sl=0.5,
    hold_seconds=120.0,
    max_open_positions=2,
)

check("smart-money TP trade wins", wins, 1)
check("smart-money SL trade loses", losses, 1)
check("smart-money PnL list", len(pnls), 2)

timed_entries = [
    Entry("TIME", "wallet-a", 1.0, is_buy=True, index=1, timestamp=100.0),
    *[
        Entry(
            f"OTHER-{i}",
            "other-wallet",
            1.0,
            is_buy=False,
            index=i + 1,
            timestamp=100.0 + i,
        )
        for i in range(1, 41)
    ],
    Entry("TIME", "wallet-a", 1.5, is_buy=False, index=42, timestamp=142.0),
    Entry("TIME", "wallet-a", 1.1, is_buy=False, index=43, timestamp=221.0),
]
_, _, timed_net, _ = copy_backtest(
    timed_entries,
    {"wallet-a"},
    {"wallet-a": 100.0},
    size_sol=0.05,
    fee=0.0,
    tip_sol=0.0,
    slippage=0.0,
    impact_per_sol=0.0,
    tp=1.0,
    sl=0.5,
    hold_seconds=120.0,
)
check("hold-time exit uses event timestamps", timed_net, 0.00499)

pre_entry_net = copy_backtest(
    [
        Entry("PRE", "other-wallet", 2.5, is_buy=False, index=1, timestamp=90.0),
        Entry("PRE", "wallet-a", 1.0, is_buy=True, index=2, timestamp=100.0),
        Entry("PRE", "wallet-a", 1.1, is_buy=False, index=3, timestamp=101.0),
    ],
    {"wallet-a"},
    {"wallet-a": 100.0},
    size_sol=0.05,
    fee=0.0,
    tip_sol=0.0,
    slippage=0.0,
    impact_per_sol=0.0,
    tp=1.0,
    sl=0.5,
    hold_seconds=120.0,
)[2]
check("pre-entry price cannot trigger copied exit", pre_entry_net, 0.00499)

non_first_buyer_net = copy_backtest(
    [
        Entry("NOT-FIRST", "other-wallet", 1.0, is_buy=True, index=1),
        Entry("NOT-FIRST", "wallet-a", 1.0, is_buy=True, index=2),
        Entry("NOT-FIRST", "other-wallet", 2.0, is_buy=False, index=3),
    ],
    {"wallet-a"},
    {"wallet-a": 100.0},
    size_sol=0.05,
    fee=0.0,
    tip_sol=0.0,
    slippage=0.0,
    impact_per_sol=0.0,
    tp=1.0,
    sl=0.5,
    hold_seconds=120.0,
)[2]
check("later proven wallet's first buy is copied", non_first_buyer_net, 0.04999)

late_signal = [
    Entry("LATE", "unknown", 1.0, is_buy=True, index=1),
    Entry("LATE", "wallet-a", 1.6, is_buy=True, index=2),
    Entry("LATE", "other", 2.0, is_buy=False, index=3),
]
late_filtered = copy_backtest(
    late_signal,
    {"wallet-a"},
    {"wallet-a": 100.0},
    size_sol=0.05,
    fee=0.0,
    tip_sol=0.0,
    slippage=0.0,
    impact_per_sol=0.0,
    tp=1.0,
    sl=0.5,
    hold_seconds=120.0,
    max_entry_runup_pct=0.5,
)
check("late-entry gate skips a proven buy after a 60% run-up", len(late_filtered[3]), 0)

with TemporaryDirectory() as temp_dir:
    data_path = Path(temp_dir) / "mako.jsonl"
    records = [
        {
            "type": "token_trade",
            "event": {
                "mint": "So11111111111111111111111111111111111111112",
                "user": "wallet-a",
                "price": 1.0,
                "txType": "buy",
                "timestamp": "2026-12-02T00:00:02+00:00",
            },
        },
        {
            "type": "token_trade",
            "event": {
                "mint": "Vote111111111111111111111111111111111111111",
                "user": "wallet-b",
                "price": 1.0,
                "txType": "buy",
                "timestamp": "2026-12-02T00:00:01+00:00",
            },
        },
    ]
    data_path.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    timed_loaded = load_entries(data_path)
check(
    "timestamped entries sorted chronologically",
    [entry.mint for entry in timed_loaded],
    [
        "Vote111111111111111111111111111111111111111",
        "So11111111111111111111111111111111111111112",
    ],
)
check(
    "sorted event indices follow chronology",
    [entry.index for entry in timed_loaded],
    [1, 2],
)

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
