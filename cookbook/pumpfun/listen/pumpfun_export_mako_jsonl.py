"""Listen to pump.fun trades and export to Mako JSONL format for backtesting.

Usage:
    uv run cookbook/pumpfun/listen/pumpfun_export_mako_jsonl.py --output rec_2024_01.jsonl

This connects via logsSubscribe or blockSubscribe and writes token_trade events
in the format expected by tools/backtest_mako.py
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

import websockets
from dotenv import load_dotenv
from solders.pubkey import Pubkey

PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
load_dotenv()

WSS_ENDPOINT = os.environ.get("SOLANA_NODE_WSS_ENDPOINT")
WEBSOCKET_MAX_MESSAGE_BYTES = 32 * 1024 * 1024


def normalize_mint(value: str | None) -> str | None:
    """Validate and normalize a mint address before writing JSONL."""
    if not value:
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def parse_trade_from_logs(logs: list[str]) -> dict | None:
    """Parse pump.fun trade from transaction logs."""
    for log in logs:
        if (
            "Program log: Instruction: Buy" in log
            or "Program log: Instruction: Sell" in log
        ):
            return {"type": "trade_detected"}
    return None


def extract_mint_and_price_from_logs(
    logs: list[str],
) -> tuple[str | None, float | None, str | None]:
    """Extract mint, price, and tx type from pump.fun transaction logs.

    The mint is validated through normalize_mint, so a token with trailing
    punctuation (e.g. the comma log lines carry) is rejected rather than
    written verbatim. Price is read only from a line naming "price"; a bare
    "amount" line's first number is a token amount, not SOL-per-token, so it
    is ignored. None price means "unknown" and the caller skips the record.
    """
    mint = None
    price = None
    tx_type = None

    for log in logs:
        if "mint" in log.lower() and len(log) > 40:
            parts = log.split()
            for p in parts:
                candidate = normalize_mint(p)
                if candidate:
                    mint = candidate
                    break

        if "price" in log.lower():
            try:
                nums = [
                    float(s)
                    for s in log.split()
                    if s.replace(".", "").replace("e-", "").isdigit()
                ]
                if nums:
                    price = nums[0]
            except (ValueError, IndexError):
                pass

        if "buy" in log.lower() and "instruction" in log.lower():
            tx_type = "buy"
        elif "sell" in log.lower() and "instruction" in log.lower():
            tx_type = "sell"

    return mint, price, tx_type


async def listen_and_export(output_file: str, listener_type: str = "logs"):
    """Listen for pump.fun trades and write to JSONL."""
    if listener_type == "logs":
        method = "logsSubscribe"
        params = [{"mentions": [str(PUMP_PROGRAM)]}, {"commitment": "confirmed"}]
    else:
        method = "blockSubscribe"
        params = [
            {"mentionsAccountOrProgram": str(PUMP_PROGRAM)},
            {
                "commitment": "confirmed",
                "encoding": "jsonParsed",
                "showRewards": False,
                "transactionDetails": "full",
                "maxSupportedTransactionVersion": 1,
            },
        ]

    print(f"Connecting via {method}...")
    print(f"Writing to {output_file}")

    os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)

    async with websockets.connect(
        WSS_ENDPOINT, max_size=WEBSOCKET_MAX_MESSAGE_BYTES
    ) as ws:
        sub_msg = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        await ws.send(sub_msg)
        print(f"Subscribed via {method}")

        with open(output_file, "a", encoding="utf-8") as f:
            while True:
                try:
                    response = await ws.recv()
                    data = json.loads(response)

                    if "method" in data and data["method"] in (
                        "logsNotification",
                        "blockNotification",
                    ):
                        if data["method"] == "logsNotification":
                            logs = data["params"]["result"]["value"]["logs"]
                            mint, price, tx_type = extract_mint_and_price_from_logs(
                                logs
                            )
                        else:
                            block = data["params"]["result"]["value"].get("block")
                            if not block or "transactions" not in block:
                                continue
                            mint, price, tx_type = None, None, None
                            for tx in block["transactions"]:
                                if "meta" in tx and "logMessages" in tx["meta"]:
                                    m, p, t = extract_mint_and_price_from_logs(
                                        tx["meta"]["logMessages"]
                                    )
                                    if m and p and t:
                                        mint, price, tx_type = m, p, t
                                        break

                        if mint and price and tx_type:
                            record = {
                                "type": "token_trade",
                                "event": {
                                    "mint": mint,
                                    "price": price,
                                    "txType": tx_type,
                                    "timestamp": datetime.utcnow().isoformat() + "Z",
                                },
                            }
                            f.write(json.dumps(record) + "\n")
                            f.flush()
                            print(
                                f"[{datetime.utcnow().isoformat()}] {tx_type.upper()} {mint[:8]}... @ {price}"
                            )

                except websockets.ConnectionClosed:
                    print("Connection closed, reconnecting...")
                    break
                except Exception as e:
                    print(f"Error: {e}")
                    await asyncio.sleep(1)


async def main():
    parser = argparse.ArgumentParser(
        description="Export pump.fun trades to Mako JSONL format"
    )
    parser.add_argument(
        "--output",
        "-o",
        default=f"rec_{datetime.utcnow().strftime('%Y%m%d')}.jsonl",
        help="Output JSONL file path",
    )
    parser.add_argument(
        "--listener",
        "-l",
        choices=["logs", "blocks"],
        default="logs",
        help="Listener type: logs (logsSubscribe) or blocks (blockSubscribe)",
    )
    args = parser.parse_args()

    if not WSS_ENDPOINT:
        print("ERROR: SOLANA_NODE_WSS_ENDPOINT not set in .env")
        sys.exit(1)

    while True:
        try:
            await listen_and_export(args.output, args.listener)
        except (websockets.WebSocketException, OSError) as e:
            print(f"Connection error: {e}")
        print("Reconnecting in 5 seconds...")
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
