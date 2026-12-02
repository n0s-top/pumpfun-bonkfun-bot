#!/usr/bin/env python3
"""Overnight data collection + backtest runner.

Runs listener for specified hours, then runs grid search backtest.
Usage:
    python tools/overnight_backtest.py --hours 8 --output rec_overnight.jsonl
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import websockets
from dotenv import load_dotenv
from solders.pubkey import Pubkey

load_dotenv()

WSS_ENDPOINT = os.environ.get("SOLANA_NODE_WSS_ENDPOINT")
PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
WEBSOCKET_MAX_MESSAGE_BYTES = 32 * 1024 * 1024


def _normalize_mint(value: str | None) -> str | None:
    """Canonical base58 mint, or None if the token is not a valid pubkey.

    Strips trailing punctuation (e.g. the comma the log lines carry) so a
    WSOL mint is never written with a trailing ",".
    """
    if not value:
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def extract_from_logs(logs: list[str]) -> tuple[str | None, float | None, str | None]:
    """Extract mint, price, and tx type from pump.fun transaction logs.

    The mint is validated through _normalize_mint; an unparseable candidate is
    rejected rather than written verbatim. Price is only taken from a line that
    names "price" (never a bare "amount" line, whose first number is a token
    amount, not SOL-per-token); None means "unknown" and the caller skips the
    record instead of inventing a constant price.
    """
    mint = None
    price = None
    tx_type = None

    for log in logs:
        if "Program log: Instruction: Buy" in log:
            tx_type = "buy"
        elif "Program log: Instruction: Sell" in log:
            tx_type = "sell"

        if "mint" in log.lower():
            parts = log.split()
            for p in parts:
                candidate = _normalize_mint(p)
                if candidate:
                    mint = candidate
                    break

        if "price" in log.lower():
            nums = re.findall(r"\d+\.?\d*", log)
            for n in nums:
                try:
                    val = float(n)
                    if 0.000001 < val < 1000:
                        price = val
                        break
                except ValueError:
                    pass

    return mint, price, tx_type


async def collect_data(output_file: str, hours: float, listener_type: str = "logs"):
    """Collect data for specified hours."""
    print(f"[{datetime.now()}] Starting data collection for {hours} hours...")
    print(f"Output: {output_file}")
    print(f"Listener: {listener_type}")
    print("Endpoint configured" if WSS_ENDPOINT else "ERROR: No WSS_ENDPOINT")

    if not WSS_ENDPOINT:
        print("ERROR: SOLANA_NODE_WSS_ENDPOINT not set in .env")
        return False

    end_time = time.time() + (hours * 3600)
    total_trades = 0

    async def write_with_count(file_path):
        nonlocal total_trades
        async with websockets.connect(WSS_ENDPOINT, max_size=32 * 1024 * 1024) as ws:
            if listener_type == "logs":
                method = "logsSubscribe"
                params = [
                    {"mentions": ["6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"]},
                    {"commitment": "confirmed"},
                ]
            else:
                method = "blockSubscribe"
                params = [
                    {
                        "mentionsAccountOrProgram": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
                    },
                    {
                        "commitment": "confirmed",
                        "encoding": "jsonParsed",
                        "showRewards": False,
                        "transactionDetails": "full",
                        "maxSupportedTransactionVersion": 1,
                    },
                ]

            sub_msg = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            )
            await ws.send(sub_msg)
            print(f"[{datetime.now()}] Subscribed via {method}")

            with open(file_path, "a", encoding="utf-8") as f:
                while time.time() < end_time:
                    try:
                        response = await asyncio.wait_for(ws.recv(), timeout=30.0)
                        data = json.loads(response)

                        if "method" in data and data["method"] in (
                            "logsNotification",
                            "blockNotification",
                        ):
                            if data["method"] == "logsNotification":
                                logs = data["params"]["result"]["value"]["logs"]
                                mint, price, tx_type = extract_from_logs(logs)
                            else:
                                block = data["params"]["result"]["value"].get("block")
                                if not block or "transactions" not in block:
                                    continue
                                mint, price, tx_type = None, None, None
                                for tx in block["transactions"]:
                                    if "meta" in tx and "logMessages" in tx["meta"]:
                                        m, p, t = extract_from_logs(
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
                                        "timestamp": datetime.utcnow().isoformat()
                                        + "Z",
                                    },
                                }
                                f.write(json.dumps(record) + "\n")
                                f.flush()
                                total_trades += 1
                                if total_trades % 10 == 0:
                                    remaining = (end_time - time.time()) / 3600
                                    print(
                                        f"[{datetime.now()}] Trades: {total_trades} | Remaining: {remaining:.1f}h"
                                    )

                    except TimeoutError:
                        # Check if time's up
                        if time.time() >= end_time:
                            break
                        continue
                    except Exception as e:
                        print(f"[{datetime.now()}] Error: {e}")
                        await asyncio.sleep(1)

    try:
        await write_with_count(output_file)
    except Exception as e:
        print(f"Collection error: {e}")
        return False

    print(f"[{datetime.now()}] Collection complete. Total trades: {total_trades}")
    return total_trades > 0


def run_grid_search(input_file: str):
    """Run backtest grid search."""
    print(f"\n[{datetime.now()}] Running grid search on {input_file}...")
    result = subprocess.run(
        [sys.executable, "tools/backtest_grid.py", input_file],
        capture_output=True,
        text=True,
        cwd=".",
    )
    print(result.stdout)
    if result.stderr:
        print(result.stderr)

    # Also save detailed results
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_json = f"backtest_results_{timestamp}.json"

    # Run with JSON output
    result2 = subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
import json, subprocess, sys
result = subprocess.run([sys.executable, "tools/backtest_mako.py", "{input_file}", "--tp", "0.5", "--sl", "0.1", "--size", "0.01"], capture_output=True, text=True)
print(result.stdout)
""",
        ],
        capture_output=True,
        text=True,
        cwd=".",
    )


def main():
    parser = argparse.ArgumentParser(description="Overnight data collection + backtest")
    parser.add_argument(
        "--hours", type=float, default=8, help="Hours to collect data (default: 8)"
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Output JSONL file (default: rec_YYYYMMDD_HHMM.jsonl)",
    )
    parser.add_argument(
        "--listener",
        "-l",
        choices=["logs", "blocks"],
        default="logs",
        help="Listener type",
    )
    parser.add_argument(
        "--skip-collect",
        action="store_true",
        help="Skip collection, only run backtest on existing file",
    )
    args = parser.parse_args()

    if args.output is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        args.output = f"rec_{timestamp}.jsonl"

    if not args.skip_collect:
        print(f"{'=' * 60}")
        print("OVERNIGHT BACKTEST RUNNER")
        print(f"{'=' * 60}")
        print(f"Start: {datetime.now()}")
        print(f"Duration: {args.hours} hours")
        print(f"Output: {args.output}")
        print(f"End (est): {datetime.now() + timedelta(hours=args.hours)}")
        print(f"{'=' * 60}\n")

        # Run collection
        success = asyncio.run(collect_data(args.output, args.hours, args.listener))

        if not success:
            print("Collection failed or no data collected.")
            sys.exit(1)

    # Run backtest
    print(f"\n{'=' * 60}")
    print("RUNNING BACKTEST")
    print(f"{'=' * 60}")
    run_grid_search(args.output)

    print(f"\n[{datetime.now()}] Complete! Results saved.")


if __name__ == "__main__":
    main()
