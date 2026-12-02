#!/usr/bin/env python3
"""Collect SOL-quoted pump.fun trades from the free public Solana WebSocket.

Usage:
    uv run tools/collect_mako.py --hours 8 --output rec_free.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

import websockets
from solders.pubkey import Pubkey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from utils.idl_parser import IDLParser  # noqa: E402

DEFAULT_WSS_ENDPOINT = "wss://api.mainnet-beta.solana.com"
PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
SOL_QUOTE_MINT = str(Pubkey.default())
WEBSOCKET_MAX_MESSAGE_BYTES = 32 * 1024 * 1024
LAMPORTS_PER_SOL = 1_000_000_000
TOKEN_DECIMALS = 6


class _WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


def _price_sol_per_token(quote_amount: int, token_amount: int) -> float | None:
    """Convert raw SOL lamports and six-decimal token units to SOL per token."""
    if quote_amount <= 0 or token_amount <= 0:
        return None
    sol = quote_amount / LAMPORTS_PER_SOL
    tokens = token_amount / (10**TOKEN_DECIMALS)
    price = sol / tokens
    return price if math.isfinite(price) and price > 0 else None


def _trade_record(
    fields: dict[str, Any], signature: str, slot: int
) -> dict[str, Any] | None:
    """Normalize one decoded TradeEvent, accepting only SOL-quoted coins."""
    mint = fields.get("mint")
    user = fields.get("user")
    quote_mint = fields.get("quote_mint")
    is_buy = fields.get("is_buy")
    if (
        not mint
        or not user
        or not isinstance(is_buy, bool)
        or str(quote_mint) != SOL_QUOTE_MINT
    ):
        return None

    try:
        mint = str(Pubkey.from_string(str(mint)))
        user = str(Pubkey.from_string(str(user)))
        quote_amount = int(fields.get("quote_amount", fields.get("sol_amount", 0)))
        token_amount = int(fields["token_amount"])
        chain_timestamp = int(fields["timestamp"])
        price = _price_sol_per_token(quote_amount, token_amount)
        if price is None:
            return None
        timestamp = datetime.fromtimestamp(chain_timestamp, UTC).isoformat()
        real_quote_reserves = fields.get(
            "real_quote_reserves", fields.get("real_sol_reserves")
        )
        real_token_reserves = fields.get("real_token_reserves")
        if real_quote_reserves is not None:
            real_quote_reserves = int(real_quote_reserves)
        if real_token_reserves is not None:
            real_token_reserves = int(real_token_reserves)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None

    event: dict[str, Any] = {
        "mint": mint,
        "user": user,
        "price": price,
        "txType": "buy" if is_buy else "sell",
        "timestamp": timestamp,
        "quote_mint": quote_mint,
        "quote_amount": quote_amount,
        "token_amount": token_amount,
        "signature": signature,
        "slot": slot,
    }
    if real_quote_reserves is not None:
        event["real_sol_reserves"] = real_quote_reserves
    if real_token_reserves is not None:
        event["real_token_reserves"] = real_token_reserves

    return {"type": "token_trade", "event": event}


def _trade_records_from_logs(
    idl: IDLParser,
    logs: list[str],
    signature: str,
    slot: int,
) -> tuple[list[dict[str, Any]], int]:
    """Decode all TradeEvents in logs; return records and non-SOL event count."""
    records: list[dict[str, Any]] = []
    non_sol_events = 0
    for log in logs:
        if not log.startswith("Program data: "):
            continue
        try:
            data = base64.b64decode(
                log.removeprefix("Program data: ").strip(), validate=True
            )
        except (binascii.Error, ValueError):
            continue
        decoded = idl.decode_event_data(data, "TradeEvent")
        if not decoded:
            continue
        fields = decoded.get("fields", {})
        quote_mint = fields.get("quote_mint")
        if quote_mint is not None and str(quote_mint) != SOL_QUOTE_MINT:
            non_sol_events += 1
            continue
        record = _trade_record(fields, signature, slot)
        if record is not None:
            records.append(record)
    return records, non_sol_events


def _notification_records(
    idl: IDLParser, result: dict[str, Any]
) -> tuple[list[dict[str, Any]], int]:
    """Ignore failed transactions and decode a logsSubscribe notification."""
    value = result.get("value", {})
    context = result.get("context", {})
    if not isinstance(value, dict) or not isinstance(context, dict):
        return [], 0
    if value.get("err") is not None:
        return [], 0
    logs = value.get("logs")
    signature = value.get("signature")
    slot = context.get("slot")
    if (
        not isinstance(logs, list)
        or not all(isinstance(log, str) for log in logs)
        or not isinstance(signature, str)
        or not isinstance(slot, int)
    ):
        return [], 0
    return _trade_records_from_logs(idl, logs, signature, slot)


def _consume_notification(
    idl: IDLParser,
    data: object,
    file: TextIO,
    seen_signatures: set[str],
) -> tuple[int, int, int]:
    """Write one notification and return written, non-SOL, and failed counts."""
    written = non_sol_count = failed_count = 0
    if not isinstance(data, dict) or data.get("method") != "logsNotification":
        return written, non_sol_count, failed_count
    params = data.get("params", {})
    if isinstance(params, dict):
        result = params.get("result", {})
        if isinstance(result, dict):
            value = result.get("value", {})
            if isinstance(value, dict):
                if value.get("err") is not None:
                    failed_count = 1
                else:
                    records, non_sol_count = _notification_records(idl, result)
                    signature = value.get("signature")
                    if (
                        records
                        and isinstance(signature, str)
                        and signature not in seen_signatures
                    ):
                        seen_signatures.add(signature)
                        for record in records:
                            file.write(json.dumps(record) + "\n")
                        file.flush()
                        written = len(records)
    return written, non_sol_count, failed_count


async def _collect_connection(
    ws: _WebSocket,
    idl: IDLParser,
    file: TextIO,
    end_time: float,
    seen_signatures: set[str],
) -> tuple[int, int, int]:
    """Subscribe and collect from one public WebSocket connection."""
    await ws.send(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "logsSubscribe",
                "params": [
                    {"mentions": [str(PUMP_PROGRAM)]},
                    {"commitment": "confirmed"},
                ],
            }
        )
    )
    print("Subscribed to pump.fun logs.")
    total = ignored_non_sol = failed_transactions = 0
    while time.monotonic() < end_time:
        timeout = min(30.0, end_time - time.monotonic())
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        except TimeoutError:
            continue
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, dict) and data.get("error"):
            print("Public RPC rejected the WebSocket subscription.")
            raise RuntimeError
        written, non_sol, failed = _consume_notification(
            idl, data, file, seen_signatures
        )
        total += written
        ignored_non_sol += non_sol
        failed_transactions += failed
        if written and total % 25 < written:
            print(
                f"Collected {total} trades; ignored non-SOL trades: {ignored_non_sol}."
            )
    return total, ignored_non_sol, failed_transactions


async def collect(output_file: str, hours: float) -> int:
    """Append decoded SOL-paired trades for a bounded live collection window."""
    if not math.isfinite(hours) or hours <= 0:
        raise ValueError(hours)

    idl = IDLParser(str(ROOT / "idl" / "pump_fun_idl.json"))
    end_time = time.monotonic() + hours * 3600
    total = ignored_non_sol = failed_transactions = 0
    seen_signatures: set[str] = set()
    output = Path(output_file)
    output.parent.mkdir(parents=True, exist_ok=True)

    print(f"Collecting {hours:g}h from the free public Solana WebSocket.")
    print(f"Writing SOL-quoted trades to {output_file}")
    with output.open("a", encoding="utf-8") as file:
        while time.monotonic() < end_time:
            try:
                async with websockets.connect(
                    DEFAULT_WSS_ENDPOINT,
                    max_size=WEBSOCKET_MAX_MESSAGE_BYTES,
                ) as ws:
                    counts = await _collect_connection(
                        ws, idl, file, end_time, seen_signatures
                    )
                    total += counts[0]
                    ignored_non_sol += counts[1]
                    failed_transactions += counts[2]
            except (websockets.WebSocketException, OSError) as exc:
                print(
                    f"Public WebSocket connection failed ({type(exc).__name__}); retrying."
                )
            if time.monotonic() < end_time:
                await asyncio.sleep(min(5.0, end_time - time.monotonic()))

    print(
        f"Finished: {total} trades saved; {ignored_non_sol} non-SOL trades "
        f"and {failed_transactions} failed transactions skipped."
    )
    return total


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect free live SOL-quoted pump.fun trades to Mako JSONL"
    )
    parser.add_argument("--hours", type=float, default=8.0)
    parser.add_argument(
        "--output",
        "-o",
        default=f"rec_free_{datetime.now(UTC).strftime('%Y%m%d')}.jsonl",
    )
    args = parser.parse_args()
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("--hours must be a positive finite number")
    asyncio.run(collect(args.output, args.hours))
    return 0


if __name__ == "__main__":
    sys.exit(main())
