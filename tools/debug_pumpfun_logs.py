#!/usr/bin/env python3
"""Test actual pump.fun trade logs parsing."""

import asyncio
import json
import os
import re
from dotenv import load_dotenv
import websockets
from solders.pubkey import Pubkey

load_dotenv()

WSS_ENDPOINT = os.environ.get("SOLANA_NODE_WSS_ENDPOINT")
PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")

# Known program IDs
TOKEN_PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
TOKEN_2022_PROGRAM = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
ASSOCIATED_TOKEN_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")
WSOL_MINT = Pubkey.from_string("So11111111111111111111111111111111111111112")

async def listen_and_print_logs():
    """Listen for pump.fun transactions and print raw logs for trades."""
    method = "logsSubscribe"
    params = [{"mentions": [str(PUMP_PROGRAM)]}, {"commitment": "confirmed"}]
    
    print(f"Connecting via {method}...")
    
    async with websockets.connect(WSS_ENDPOINT, max_size=32 * 1024 * 1024) as ws:
        sub_msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        await ws.send(sub_msg)
        print(f"Subscribed via {method}")
        
        count = 0
        while count < 10:
            try:
                response = await asyncio.wait_for(ws.recv(), timeout=30.0)
                data = json.loads(response)
                
                if "method" in data and data["method"] == "logsNotification":
                    logs = data["params"]["result"]["value"]["logs"]
                    
                    # Check if it's a buy/sell
                    is_buy = any("Instruction: Buy" in log for log in logs)
                    is_sell = any("Instruction: Sell" in log for log in logs)
                    
                    if is_buy or is_sell:
                        print(f"\n{'='*80}")
                        print(f"TRADE: {'BUY' if is_buy else 'SELL'}")
                        print(f"{'='*80}")
                        for i, log in enumerate(logs):
                            print(f"  [{i}] {log}")
                        count += 1
                        
            except asyncio.TimeoutError:
                continue
            except Exception as e:
                print(f"Error: {e}")
                await asyncio.sleep(1)

if __name__ == "__main__":
    asyncio.run(listen_and_print_logs())