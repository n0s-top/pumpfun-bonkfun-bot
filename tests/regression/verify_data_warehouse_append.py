"""Verify warehouse flushes keep complete, append-only daily Parquet files."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import pyarrow.parquet as pq  # noqa: E402

from trading.data_warehouse import DataWarehouse  # noqa: E402


def record(timestamp: datetime, mint: str) -> dict[str, object]:
    return {
        "timestamp": int(timestamp.timestamp() * 1_000_000),
        "mint": mint,
        "wallet": "wallet",
        "is_buy": True,
        "sol_amount": 1.0,
        "token_amount": 2.0,
        "price_sol_per_token": 0.5,
        "signature": mint,
        "slot": 1,
    }


with TemporaryDirectory() as temp_dir:
    warehouse = DataWarehouse(temp_dir)
    warehouse._buffers["trade"] = [  # noqa: SLF001
        record(datetime(2026, 12, 3, tzinfo=UTC), "day-three"),
        record(datetime(2026, 12, 4, tzinfo=UTC), "day-four"),
    ]
    warehouse._flush_table("trade")  # noqa: SLF001

    # A later process must add a new complete file instead of truncating the day.
    next_run = DataWarehouse(temp_dir)
    next_run._buffers["trade"] = [  # noqa: SLF001
        record(datetime(2026, 12, 4, 1, tzinfo=UTC), "next-run")
    ]
    next_run._flush_table("trade")  # noqa: SLF001

    day_three = list(Path(temp_dir).glob("trade/date=2026-12-03/*.parquet"))
    day_four = list(Path(temp_dir).glob("trade/date=2026-12-04/*.parquet"))
    assert len(day_three) == 1  # noqa: S101
    assert len(day_four) == 2  # noqa: S101, PLR2004
    assert sum(pq.read_table(path).num_rows for path in day_three + day_four) == 3  # noqa: S101, PLR2004

print("PASS warehouse flushes create readable daily files and preserve prior runs")
