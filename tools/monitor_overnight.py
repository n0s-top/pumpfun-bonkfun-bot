#!/usr/bin/env python3
"""Monitor overnight backtest progress."""

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path


def monitor():
    data_file = Path("rec_overnight.jsonl")
    log_file = Path("quant_trading.log")

    print(f"Monitoring overnight backtest...")
    print(f"Data file: {data_file}")
    print(f"Press Ctrl+C to stop monitoring\n")

    last_size = 0
    last_lines = 0

    try:
        while True:
            if data_file.exists():
                size = data_file.stat().st_size
                with open(data_file, "r") as f:
                    lines = sum(1 for _ in f)

                if lines != last_lines:
                    # Show last few trades
                    with open(data_file, "r") as f:
                        all_lines = f.readlines()
                        for line in all_lines[-5:]:
                            try:
                                rec = json.loads(line)
                                ev = rec.get("event", {})
                                print(f"  {ev.get('txType', '?').upper()} {ev.get('mint', '?')[:8]}... @ {ev.get('price', 0)}")
                            except:
                                pass

                    print(f"[{datetime.now()}] Total trades: {lines} (+{lines - last_lines}) | File: {size/1024:.1f} KB")
                    last_lines = lines
                    last_size = size

            if log_file.exists():
                with open(log_file, "r") as f:
                    log_lines = f.readlines()
                    for line in log_lines[-3:]:
                        if "trading" in line.lower() or "backtest" in line.lower() or "error" in line.lower():
                            print(f"  LOG: {line.strip()}")

            time.sleep(10)

    except KeyboardInterrupt:
        print("\nMonitoring stopped.")


if __name__ == "__main__":
    monitor()