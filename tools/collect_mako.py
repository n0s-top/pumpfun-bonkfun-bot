#!/usr/bin/env python3
"""Collect real pump.fun trades to Mako JSONL using the project's IDL decoder.

Unlike the regex-based collectors, this decodes the on-chain TradeEvent from
each transaction's "Program data:" log lines with the vendored pump.fun IDL, so
`mint`, `price` (SOL per token) and `txType` are the values the program emitted.

Usage:
    uv run tools/collect_mako.py --hours 8 --output rec_overnight.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import websockets
from dotenv import load_dotenv
from solders.pubkey import Pubkey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from utils.idl_parser import IDLParser  # noqa: E402

load_dotenv()

WSS_ENDPOINT = os.environ.get("SOLANA_NODE_WSS_ENDPOINT")
PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
WEBSOCKET_MAX_MESSAGE_BYTES = 32 * 1024 * 1024

# pump.fun mints use 6 decimals; the raw sol/token ratio scaled by 1e-3 gives
# SOL per token. A constant per-mint scale keeps TP/SL fractions exact.
TOKEN_DECIMALS = 6
LAMPORTS_PER_SOL = 1_000_000_000


def _price_sol_per_token(sol_amount: int, token_amount: int) -> float | None:
    """SOL per token from a TradeEvent's raw amounts, or None if unusable."""
    if token_amount <= 0 or sol_amount < 0:
        return None
    sol = sol_amount / LAMPORTS_PER_SOL
    tokens = token_amount / (10**TOKEN_DECIMALS)
    if tokens <= 0:
        return None
    return sol / tokens


def _trade_from_logs(idl: IDLParser, logs: list[str]) -> dict | None:
    """Decode the first pump.fun TradeEvent in a transaction's log lines."""
    for log in logs:
        if not log.startswith("Program data: "):
            continue
        try:
            import base64

            data = base64.b64decode(log.split("Program data: ", 1)[1].strip())
        except (ValueError, TypeError):
            continue
        decoded = idl.decode_event_data(data, "TradeEvent")
        if not decoded:
            continue
        fields = decoded.get("fields", {})
        is_buy = fields.get("is_buy")
        if is_buy is None:
            continue
        mint = fields.get("mint")
        price = _price_sol_per_token(
            int(fields.get("sol_amount", 0)), int(fields.get("token_amount", 0))
        )
        if not mint or price is None or price <= 0:
            continue
        event = {
            "mint": str(mint),
            "price": price,
            "txType": "buy" if is_buy else "sell",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        # user + real reserves let a reputation graph and a constant-product
        # impact model be built offline; both are absent from price-only files.
        user = fields.get("user")
        if user is not None:
            event["user"] = str(user)
        real_sol = fields.get("real_sol_reserves")
        real_tok = fields.get("real_token_reserves")
        if real_sol is not None and real_tok is not None:
            event["real_sol_reserves"] = int(real_sol)
            event["real_token_reserves"] = int(real_tok)
        return {"type": "token_trade", "event": event}
    return None


async def collect(output_file: str, hours: float) -> int:
    """Subscribe to pump.fun logs and append decoded trades for `hours`."""
    if not WSS_ENDPOINT:
        print("ERROR: SOLANA_NODE_WSS_ENDPOINT not set in .env")
        return 0

    idl = IDLParser(str(ROOT / "idl" / "pump_fun_idl.json"))
    end_time = time.time() + hours * 3600
    total = 0
    Path(output_file).parent.mkdir(parents=True, exist_ok=True)

    print(f"[{datetime.now()}] Collecting {hours}h -> {output_file}")
    while time.time() < end_time:
        try:
            async with websockets.connect(
                WSS_ENDPOINT, max_size=WEBSOCKET_MAX_MESSAGE_BYTES
            ) as ws:
                sub = json.dumps(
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
                await ws.send(sub)
                print(f"[{datetime.now()}] Subscribed via logsSubscribe")

                with open(output_file, "a", encoding="utf-8") as f:
                    while time.time() < end_time:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
                        except asyncio.TimeoutError:
                            continue
                        data = json.loads(raw)
                        if data.get("method") != "logsNotification":
                            continue
                        logs = data["params"]["result"]["value"]["logs"]
                        rec = _trade_from_logs(idl, logs)
                        if rec is None:
                            continue
                        f.write(json.dumps(rec) + "\n")
                        f.flush()
                        total += 1
                        if total % 25 == 0:
                            left = (end_time - time.time()) / 3600
                            print(
                                f"[{datetime.now()}] trades={total} remaining={left:.1f}h"
                            )
        except (websockets.WebSocketException, OSError) as e:
            print(f"[{datetime.now()}] connection error: {e}; reconnecting in 5s")
            await asyncio.sleep(5)

    print(f"[{datetime.now()}] Done. trades={total}")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Collect real pump.fun trades (Mako JSONL)"
    )
    ap.add_argument("--hours", type=float, default=8.0)
    ap.add_argument("--output", "-o", default="rec_overnight.jsonl")
    args = ap.parse_args()
    total = asyncio.run(collect(args.output, args.hours))
    return 0 if total > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
