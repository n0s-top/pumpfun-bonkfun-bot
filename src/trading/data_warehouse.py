"""Data warehouse for smart-money copy strategy: point-in-time features for ML.

Writes Parquet files partitioned by date for efficient time-series queries.
Schema is append-only; each run adds new rows. Columns are designed for
purged walk-forward validation: no leakage from future data.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq

from utils.logger import get_logger

if TYPE_CHECKING:
    from interfaces.core import TokenInfo

logger = get_logger(__name__)

SCHEMA_LAUNCH = pa.schema(
    [
        ("timestamp", pa.timestamp("us", tz="UTC")),
        ("mint", pa.string()),
        ("name", pa.string()),
        ("symbol", pa.string()),
        ("creator", pa.string()),
        ("bonding_curve", pa.string()),
        ("quote_mint", pa.string()),
        ("platform", pa.string()),
        ("signature", pa.string()),
        ("slot", pa.int64()),
    ]
)

SCHEMA_TRADE = pa.schema(
    [
        ("timestamp", pa.timestamp("us", tz="UTC")),
        ("mint", pa.string()),
        ("wallet", pa.string()),
        ("is_buy", pa.bool_()),
        ("sol_amount", pa.float64()),
        ("token_amount", pa.float64()),
        ("price_sol_per_token", pa.float64()),
        ("signature", pa.string()),
        ("slot", pa.int64()),
    ]
)

SCHEMA_COPY_DECISION = pa.schema(
    [
        ("timestamp", pa.timestamp("us", tz="UTC")),
        ("mint", pa.string()),
        ("source_wallet", pa.string()),
        ("source_wallet_score", pa.float64()),
        ("entry_price", pa.float64()),
        ("buy_amount_sol", pa.float64()),
        ("modeled_impact_pct", pa.float64()),
        ("tx_signature", pa.string()),
        ("fill_price", pa.float64()),
        ("latency_ms", pa.float64()),
        ("slippage_diff", pa.float64()),
    ]
)

SCHEMA_EXIT = pa.schema(
    [
        ("timestamp", pa.timestamp("us", tz="UTC")),
        ("mint", pa.string()),
        ("source_wallet", pa.string()),
        ("entry_price", pa.float64()),
        ("exit_price", pa.float64()),
        ("exit_reason", pa.string()),
        ("hold_seconds", pa.float64()),
        ("pnl_pct", pa.float64()),
        ("pnl_sol", pa.float64()),
        ("sell_tx_signature", pa.string()),
        ("exit_latency_ms", pa.float64()),
        ("modeled_impact_pct", pa.float64()),
        ("actual_slippage_pct", pa.float64()),
    ]
)

SCHEMA_WALLET_FEATURES = pa.schema(
    [
        ("date", pa.date32()),
        ("wallet", pa.string()),
        ("total_trades", pa.int64()),
        ("win_rate", pa.float64()),
        ("avg_pnl_pct", pa.float64()),
        ("total_pnl_sol", pa.float64()),
        ("score", pa.float64()),
        ("days_active", pa.int64()),
        ("last_active", pa.timestamp("us", tz="UTC")),
        ("cluster_id", pa.string()),
    ]
)


def _sig_str(value: object) -> str:
    """A signature as the base58 text the Parquet string column needs.

    A solders `Signature` is not a str, so pyarrow rejects it; normalize here,
    at the write boundary, so every caller is safe.
    """
    return "" if value is None else str(value)


class DataWarehouse:
    """Append-only Parquet writer partitioned by date."""

    def __init__(self, base_path: str = "data/warehouse") -> None:
        self.base_path = Path(base_path)
        self._buffers: dict[str, list[dict]] = {}
        self._buffer_size = 100
        self._flush_task: asyncio.Task | None = None

    def _table_path(self, table: str, dt: datetime) -> Path:
        date_str = dt.strftime("%Y-%m-%d")
        path = self.base_path / table / f"date={date_str}"
        path.mkdir(parents=True, exist_ok=True)
        return path / f"{table}_{date_str}_{uuid.uuid4().hex}.parquet"

    def _get_schema(self, table: str) -> pa.Schema:
        return {
            "launch": SCHEMA_LAUNCH,
            "trade": SCHEMA_TRADE,
            "copy_decision": SCHEMA_COPY_DECISION,
            "exit": SCHEMA_EXIT,
            "wallet_features": SCHEMA_WALLET_FEATURES,
        }[table]

    def _buffer_record(self, table: str, record: dict) -> None:
        if table not in self._buffers:
            self._buffers[table] = []
        self._buffers[table].append(record)
        if len(self._buffers[table]) >= self._buffer_size:
            self._flush_table(table)

    def _flush_table(self, table: str) -> None:
        if table not in self._buffers or not self._buffers[table]:
            return
        records = self._buffers[table]
        by_date: dict[str, list[dict]] = {}
        for record in records:
            dt = datetime.fromtimestamp(record["timestamp"] / 1_000_000, tz=UTC)
            by_date.setdefault(dt.strftime("%Y-%m-%d"), []).append(record)

        written: list[Path] = []
        try:
            for date, date_records in by_date.items():
                dt = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=UTC)
                path = self._table_path(table, dt)
                temp_path = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                try:
                    table_obj = pa.Table.from_pylist(
                        date_records, schema=self._get_schema(table)
                    )
                    pq.write_table(table_obj, temp_path, compression="zstd")
                    temp_path.replace(path)
                    written.append(path)
                finally:
                    temp_path.unlink(missing_ok=True)
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        self._buffers[table] = []

    async def _periodic_flush(self) -> None:
        while True:
            await asyncio.sleep(10.0)
            for table in list(self._buffers.keys()):
                try:
                    self._flush_table(table)
                except Exception:
                    logger.exception("Could not flush warehouse table %s", table)

    async def start(self) -> None:
        if self._flush_task is None:
            self._flush_task = asyncio.create_task(
                self._periodic_flush(), name="warehouse-flush"
            )

    async def stop(self) -> None:
        try:
            for table in list(self._buffers.keys()):
                self._flush_table(table)
        finally:
            if self._flush_task:
                self._flush_task.cancel()
                try:
                    await self._flush_task
                except asyncio.CancelledError:
                    pass

    def record_launch(self, token_info: TokenInfo, signature: str, slot: int) -> None:
        dt = datetime.now(UTC)
        self._buffer_record(
            "launch",
            {
                "timestamp": int(dt.timestamp() * 1_000_000),
                "mint": str(token_info.mint),
                "name": token_info.name,
                "symbol": token_info.symbol,
                "creator": str(token_info.creator) if token_info.creator else "",
                "bonding_curve": str(token_info.bonding_curve)
                if token_info.bonding_curve
                else "",
                "quote_mint": str(token_info.quote_mint)
                if token_info.quote_mint
                else "",
                "platform": token_info.platform.value
                if hasattr(token_info.platform, "value")
                else str(token_info.platform),
                "signature": _sig_str(signature),
                "slot": slot,
            },
        )

    def record_trade(  # noqa: PLR0913, PLR0917
        self,
        mint: str,
        wallet: str,
        is_buy: bool,  # noqa: FBT001
        sol_amount: float,
        token_amount: float,
        price: float,
        signature: str,
        slot: int,
    ) -> None:
        dt = datetime.now(UTC)
        self._buffer_record(
            "trade",
            {
                "timestamp": int(dt.timestamp() * 1_000_000),
                "mint": mint,
                "wallet": wallet,
                "is_buy": is_buy,
                "sol_amount": sol_amount,
                "token_amount": token_amount,
                "price_sol_per_token": price,
                "signature": _sig_str(signature),
                "slot": slot,
            },
        )

    def record_copy_decision(  # noqa: PLR0913, PLR0917
        self,
        mint: str,
        source_wallet: str,
        source_wallet_score: float,
        entry_price: float,
        buy_amount_sol: float,
        modeled_impact_pct: float,
        tx_signature: str,
        fill_price: float,
        latency_ms: float,
        slippage_diff: float,
    ) -> None:
        dt = datetime.now(UTC)
        self._buffer_record(
            "copy_decision",
            {
                "timestamp": int(dt.timestamp() * 1_000_000),
                "mint": mint,
                "source_wallet": source_wallet,
                "source_wallet_score": source_wallet_score,
                "entry_price": entry_price,
                "buy_amount_sol": buy_amount_sol,
                "modeled_impact_pct": modeled_impact_pct,
                "tx_signature": _sig_str(tx_signature),
                "fill_price": fill_price,
                "latency_ms": latency_ms,
                "slippage_diff": slippage_diff,
            },
        )

    def record_exit(  # noqa: PLR0913, PLR0917
        self,
        mint: str,
        source_wallet: str,
        entry_price: float,
        exit_price: float,
        exit_reason: str,
        hold_seconds: float,
        pnl_pct: float,
        pnl_sol: float,
        sell_tx_signature: str,
        exit_latency_ms: float,
        modeled_impact_pct: float,
        actual_slippage_pct: float,
    ) -> None:
        dt = datetime.now(UTC)
        self._buffer_record(
            "exit",
            {
                "timestamp": int(dt.timestamp() * 1_000_000),
                "mint": mint,
                "source_wallet": source_wallet,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "exit_reason": exit_reason,
                "hold_seconds": hold_seconds,
                "pnl_pct": pnl_pct,
                "pnl_sol": pnl_sol,
                "sell_tx_signature": _sig_str(sell_tx_signature),
                "exit_latency_ms": exit_latency_ms,
                "modeled_impact_pct": modeled_impact_pct,
                "actual_slippage_pct": actual_slippage_pct,
            },
        )

    def record_wallet_features(self, features: dict[str, Any]) -> None:
        self._buffer_record("wallet_features", features)


_warehouse: DataWarehouse | None = None


def get_warehouse(base_path: str = "data/warehouse") -> DataWarehouse:
    global _warehouse
    if _warehouse is None:
        _warehouse = DataWarehouse(base_path)
    return _warehouse


async def init_warehouse(base_path: str = "data/warehouse") -> DataWarehouse:
    wh = get_warehouse(base_path)
    await wh.start()
    return wh


async def close_warehouse() -> None:
    global _warehouse
    if _warehouse:
        await _warehouse.stop()
        _warehouse = None
