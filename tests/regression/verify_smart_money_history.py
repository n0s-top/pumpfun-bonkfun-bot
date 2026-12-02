"""Verify recent-wallet discovery uses cost-adjusted, first-buy copy outcomes."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from solders.pubkey import Pubkey  # noqa: E402

from trading import smart_money_copy_trader  # noqa: E402
from trading.smart_money_copy_trader import (  # noqa: E402
    copy_signal_block_reason,
    should_copy_wallet_buy,
)
from trading.smart_money_history import (  # noqa: E402
    CopyModel,
    copy_exit_thresholds,
    discover_profitable_wallets,
)

failures: list[str] = []
BEST_TRADE_INDEX = 11


def check(name: str, got: object, want: object) -> None:
    passed = got == want
    if isinstance(want, float):
        passed = abs(float(got) - want) < 1e-12
    if not passed:
        failures.append(name)
    print(f"{'PASS' if passed else 'FAIL'} {name}: got={got!r} want={want!r}")


def make_trade(
    mint: str,
    user: str,
    price: float,
    side: str,
    timestamp: float,
    slot: int | None = None,
) -> dict:
    event = {
        "mint": mint,
        "user": user,
        "price": price,
        "quote_mint": str(Pubkey.default()),
        "txType": side,
        "timestamp": datetime.fromtimestamp(timestamp, UTC).isoformat(),
    }
    if slot is not None:
        event["slot"] = slot
    return {
        "type": "token_trade",
        "event": event,
    }


with TemporaryDirectory() as temp_dir:
    history_path = Path(temp_dir) / "trades.jsonl"
    records: list[dict] = []
    start = 1_000_000.0
    for index in range(12):
        mint = str(Pubkey.from_bytes(bytes([index + 1]) * 32))
        records.extend(
            [
                make_trade(mint, "unknown-first", 3.0, "buy", start + index * 3),
                make_trade(
                    mint, "wallet-profitable", 1.0, "buy", start + index * 3 + 1
                ),
                make_trade(mint, "other", 3.0, "sell", start + index * 3 + 2),
            ]
        )
    for index in range(12):
        mint = str(Pubkey.from_bytes(bytes([index + 20]) * 32))
        records.extend(
            [
                make_trade(mint, "unknown-first", 3.0, "buy", start + 30 + index * 3),
                make_trade(
                    mint, "wallet-dependent", 1.0, "buy", start + 31 + index * 3
                ),
                make_trade(
                    mint,
                    "other",
                    10.0 if index == BEST_TRADE_INDEX else 0.4,
                    "sell",
                    start + 32 + index * 3,
                ),
            ]
        )
    history_path.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    model = CopyModel(
        size_sol=0.05,
        fee=0.0,
        tip_sol=0.0,
        buy_slippage=0.0,
        sell_slippage=0.0,
        impact_per_sol=0.0,
        take_profit=1.0,
        stop_loss=0.5,
        hold_seconds=120.0,
    )
    discovery = discover_profitable_wallets(
        history_path,
        model=model,
        min_trades=12,
        max_age_seconds=1_000_000,
        as_of=start + 100,
    )
    stale_discovery = discover_profitable_wallets(
        history_path,
        model=model,
        max_age_seconds=7 * 24 * 60 * 60,
        as_of=start + 8 * 24 * 60 * 60,
    )

    clustered_path = Path(temp_dir) / "clustered.jsonl"
    clustered_records: list[dict] = []
    for index in range(12):
        mint = str(Pubkey.from_bytes(bytes([index + 40]) * 32))
        slot = 500 if index == 0 else 501 + index
        clustered_records.append(
            make_trade(mint, "wallet-clustered", 1.0, "buy", start + index * 3, slot)
        )
        if index == 0:
            clustered_records.extend(
                [
                    make_trade(mint, "bundle-a", 1.0, "buy", start + 0.1, slot),
                    make_trade(mint, "bundle-b", 1.0, "buy", start + 0.2, slot),
                ]
            )
        clustered_records.append(
            make_trade(mint, "other", 2.0, "sell", start + index * 3 + 1, slot + 1)
        )
    clustered_path.write_text(
        "".join(json.dumps(record) + "\n" for record in clustered_records),
        encoding="utf-8",
    )
    clustered_discovery = discover_profitable_wallets(
        clustered_path,
        model=model,
        min_trades=12,
        max_age_seconds=1_000_000,
        as_of=start + 100,
    )

    late_path = Path(temp_dir) / "late.jsonl"
    late_records: list[dict] = []
    for index in range(12):
        mint = str(Pubkey.from_bytes(bytes([index + 60]) * 32))
        late_records.extend(
            [
                make_trade(mint, "unknown", 1.0, "buy", start + index * 3),
                make_trade(mint, "wallet-late", 1.6, "buy", start + index * 3 + 1),
                make_trade(mint, "other", 3.0, "sell", start + index * 3 + 2),
            ]
        )
    late_path.write_text(
        "".join(json.dumps(record) + "\n" for record in late_records),
        encoding="utf-8",
    )
    late_discovery = discover_profitable_wallets(
        late_path,
        model=model,
        min_trades=12,
        max_age_seconds=1_000_000,
        max_entry_runup_pct=0.5,
        as_of=start + 100,
    )

check(
    "proven wallet's first buy is scored after unknown buyers",
    [candidate.wallet for candidate in discovery.candidates],
    ["wallet-profitable"],
)
check("history events are parsed", discovery.accepted_events, 72)
check(
    "same-slot groups of three wallets are excluded from wallet scoring",
    clustered_discovery.skipped_bundle_buys,
    3,
)
check(
    "bundle-like first buy cannot supply the minimum history sample",
    [candidate.wallet for candidate in clustered_discovery.candidates],
    [],
)
check("history scoring filters late entries", late_discovery.skipped_late_entries, 12)
check(
    "late entries cannot qualify a wallet",
    "wallet-late" in [candidate.wallet for candidate in late_discovery.candidates],
    False,
)
thresholds = copy_exit_thresholds(
    1.2,
    CopyModel(
        size_sol=0.05,
        fee=0.0,
        tip_sol=0.0,
        buy_slippage=0.0,
        sell_slippage=0.0,
        impact_per_sol=0.0,
        take_profit=0.5,
        stop_loss=0.5,
        hold_seconds=120.0,
    ),
)
check("TP threshold uses the modeled fill", thresholds[0], 1.8)
check("SL threshold uses the modeled fill", thresholds[1], 0.6)
check(
    "first buy by a proven wallet is copied after unknown buyers",
    should_copy_wallet_buy(
        "mint",
        "proven",
        is_buy=True,
        proven_wallets={"proven"},
        learned_wallets=set(),
        copied_mints=set(),
    ),
    True,
)
check(
    "a mint already copied is not bought twice",
    should_copy_wallet_buy(
        "mint",
        "proven",
        is_buy=True,
        proven_wallets={"proven"},
        learned_wallets=set(),
        copied_mints={"mint"},
    ),
    False,
)
check(
    "creator wallet is blocked",
    copy_signal_block_reason(
        wallet="creator",
        creator_wallets={"creator"},
        launch_slot=10,
        signal_slot=11,
        reference_price=1.0,
        signal_price=1.2,
        max_entry_runup_pct=0.5,
    ),
    "source wallet is the token creator",
)
check(
    "same-slot launch buys are blocked",
    copy_signal_block_reason(
        wallet="source",
        creator_wallets=set(),
        launch_slot=10,
        signal_slot=10,
        reference_price=1.0,
        signal_price=1.1,
        max_entry_runup_pct=0.5,
    ),
    "source buy landed in the token's creation slot",
)
check(
    "late signal above configured run-up is blocked",
    copy_signal_block_reason(
        wallet="source",
        creator_wallets=set(),
        launch_slot=10,
        signal_slot=12,
        reference_price=1.0,
        signal_price=1.51,
        max_entry_runup_pct=0.5,
    ),
    "price has exceeded the allowed run-up",
)
check(
    "signal within configured run-up remains eligible",
    copy_signal_block_reason(
        wallet="source",
        creator_wallets=set(),
        launch_slot=10,
        signal_slot=12,
        reference_price=1.0,
        signal_price=1.5,
        max_entry_runup_pct=0.5,
    ),
    None,
)
check(
    "wallets outside the recent history window are excluded",
    stale_discovery.candidates,
    [],
)


class FakeResponse:
    def __init__(self, rows: list[dict]) -> None:
        self.payload = json.dumps({"wallets": rows}).encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


now = datetime.now(UTC)
api_rows = [
    {"wallet": "active", "score": 90, "last_active_at": now.isoformat()},
    {
        "wallet": "stale",
        "score": 100,
        "last_active_at": datetime.fromtimestamp(
            now.timestamp() - 8 * 24 * 60 * 60, UTC
        ).isoformat(),
    },
    {"wallet": "no-timestamp", "score": 90},
]
with patch.object(
    smart_money_copy_trader.urllib.request,
    "urlopen",
    return_value=FakeResponse(api_rows),
):
    api_wallets = smart_money_copy_trader.fetch_proven_wallets()
check(
    "API merge excludes stale wallets and accepts rows without recency data",
    api_wallets,
    {"active", "no-timestamp"},
)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
