"""Offline verifier for Bitquery historical trade normalization."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from tools.download_bitquery_pumpfun import (  # noqa: E402
    PUMP_FUN_PROGRAM,
    WSOL_MINT,
    DownloadOptions,
    build_query,
    download,
    normalize_trade,
)

failures: list[str] = []


def check(name: str, got: object, want: object) -> None:
    if got != want:
        failures.append(name)
    print(f"{'PASS' if got == want else 'FAIL'} {name}: got={got!r} want={want!r}")


row = {
    "Block": {"Time": "2026-12-01T12:30:00Z"},
    "Side": "Buy",
    "Price": "0.0000025",
    "Amounts": {"Base": "1000", "Quote": "0.0025"},
    "Trader": {"Address": "wallet"},
    "TransactionHeader": {"Hash": "signature"},
    "Pair": {
        "Market": {"Program": PUMP_FUN_PROGRAM},
        "Token": {"Address": "mint"},
        "QuoteToken": {"Address": WSOL_MINT, "Symbol": "SOL", "IsNative": False},
    },
}

trade = normalize_trade(row)
check("trade converted to Mako type", trade["type"] if trade else None, "token_trade")
check(
    "side and trader preserved",
    (trade["event"]["txType"], trade["event"]["user"]) if trade else None,
    ("buy", "wallet"),
)
check(
    "quote amount preserved",
    trade["event"]["quote_amount"] if trade else None,
    "0.0025",
)
check(
    "timestamp normalized to UTC",
    trade["event"]["timestamp"] if trade else None,
    "2026-12-01T12:30:00+00:00",
)

non_sol = {
    **row,
    "Pair": {
        **row["Pair"],
        "QuoteToken": {"Address": "usdc-mint", "Symbol": "USDC", "IsNative": False},
    },
}
check("non-SOL quote rejected", normalize_trade(non_sol), None)
check(
    "invalid price rejected",
    normalize_trade({**row, "Price": "nan"}),
    None,
)
check(
    "non-Pump.fun program rejected",
    normalize_trade(
        {
            **row,
            "Pair": {
                **row["Pair"],
                "Market": {"Program": "other-program"},
            },
        }
    ),
    None,
)

start = datetime(2026, 12, 1, tzinfo=UTC)
end = datetime(2026, 12, 2, tzinfo=UTC)
query = build_query(page_size=100, offset=200)
check("query filters Pump.fun program", PUMP_FUN_PROGRAM in query, want=True)
check("query page cap and offset", "count: 100, offset: 200" in query, want=True)

requested_offsets: list[str] = []
requested_variables: list[dict[str, str]] = []


def fake_request_page(
    query_text: str, _token: str, variables: dict[str, str]
) -> dict[str, object]:
    requested_offsets.append(query_text)
    requested_variables.append(variables)
    if "offset: 0" in query_text:
        return {"Trading": {"Trades": [row, row]}}
    return {"Trading": {"Trades": [{**row, "TransactionHeader": {"Hash": "next"}}]}}


with TemporaryDirectory() as temp_dir:
    output = Path(temp_dir) / "trades.jsonl"
    with patch(
        "tools.download_bitquery_pumpfun._request_page",
        side_effect=fake_request_page,
    ):
        rows_seen, rows_written = download(
            "not-a-real-token",
            DownloadOptions(
                output=output,
                start=start,
                end=end,
                page_size=2,
                max_pages=3,
                chunk_hours=24,
            ),
        )
    check("pagination stops at short page", len(requested_offsets), 2)
    check(
        "requests carry bounded timestamp variables",
        requested_variables[0],
        {"start": "2026-12-01T00:00:00Z", "end": "2026-12-02T00:00:00Z"},
    )
    check("duplicate rows deduplicated", rows_written, 2)
    check("rows seen includes duplicate", rows_seen, 3)
    check("JSONL output is readable", len(output.read_text().splitlines()), 2)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
