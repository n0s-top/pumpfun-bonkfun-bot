"""Convert captured pump.fun transaction JSON files to Mako JSONL format.

Usage:
    python tools/convert_captured_to_mako.py --input-dir blocksubscribe-transactions --output rec_mako.jsonl
"""

import argparse
import json
import sys
from pathlib import Path
from solders.transaction import VersionedTransaction
from solders.message import MessageV0
from solders.pubkey import Pubkey

PUMP_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")


def parse_pumpfun_instruction(ix_data: bytes, accounts: list[Pubkey]) -> dict | None:
    """Parse pump.fun buy/sell instruction data."""
    if len(ix_data) < 8:
        return None

    discriminator = ix_data[:8]
    data = ix_data[8:]

    # pump.fun discriminators (from IDL)
    BUY_DISCRIMINATOR = bytes([102, 6, 61, 18, 1, 218, 235, 234])  # buy
    SELL_DISCRIMINATOR = bytes([51, 230, 133, 164, 165, 18, 182, 29])  # sell
    BUY_V2_DISCRIMINATOR = bytes([183, 18, 70, 156, 148, 109, 161, 34])  # buy_v2
    SELL_V2_DISCRIMINATOR = bytes([223, 197, 205, 36, 43, 198, 222, 116])  # sell_v2

    tx_type = None
    if discriminator in (BUY_DISCRIMINATOR, BUY_V2_DISCRIMINATOR):
        tx_type = "buy"
    elif discriminator in (SELL_DISCRIMINATOR, SELL_V2_DISCRIMINATOR):
        tx_type = "sell"
    else:
        return None

    # For buy_v2/sell_v2, the amount is in the first 8 bytes after discriminator
    # This is simplified - real parsing needs the full IDL layout
    return {"tx_type": tx_type, "accounts": [str(a) for a in accounts]}


def extract_from_transaction(tx_json: dict) -> list[dict]:
    """Extract pump.fun trades from a transaction JSON."""
    records = []

    try:
        # Parse transaction
        if "transaction" in tx_json:
            tx_data = tx_json["transaction"]
            if isinstance(tx_data, list) and len(tx_data) > 1:
                # base64 encoded
                import base64
                tx_bytes = base64.b64decode(tx_data[0])
            else:
                return records
        else:
            return records

        tx = VersionedTransaction.from_bytes(tx_bytes)
        message = tx.message

        if isinstance(message, MessageV0):
            # Find pump.fun program instructions
            for ix_idx, ix in enumerate(message.instructions):
                program_id = message.account_keys[ix.program_id_index]
                if str(program_id) == str(PUMP_PROGRAM):
                    ix_data = bytes(ix.data)
                    accounts = [message.account_keys[i] for i in ix.accounts]
                    parsed = parse_pumpfun_instruction(ix_data, accounts)
                    if parsed:
                        # Try to extract mint from accounts
                        # Account layout for buy_v2: [global, fee_recipient, mint, bonding_curve, ...]
                        mint = None
                        if len(accounts) > 2:
                            mint = str(accounts[2])  # mint is typically at index 2

                        # Price extraction would need curve state - simplified here
                        records.append({
                            "type": "token_trade",
                            "event": {
                                "mint": mint or "unknown",
                                "price": 0.0,  # Would need curve read
                                "txType": parsed["tx_type"],
                                "signature": str(tx.signatures[0]),
                            },
                        })

    except Exception as e:
        pass

    return records


def main():
    parser = argparse.ArgumentParser(description="Convert captured transactions to Mako JSONL")
    parser.add_argument("--input-dir", "-i", default="blocksubscribe-transactions",
                        help="Directory with captured transaction JSON files")
    parser.add_argument("--output", "-o", default="rec_mako.jsonl",
                        help="Output JSONL file")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    if not input_dir.exists():
        print(f"Input directory not found: {input_dir}")
        sys.exit(1)

    files = list(input_dir.glob("*.json"))
    print(f"Found {len(files)} transaction files")

    count = 0
    with open(args.output, "w", encoding="utf-8") as out_f:
        for i, file_path in enumerate(files):
            if i % 100 == 0:
                print(f"Processing {i}/{len(files)}...")

            try:
                with open(file_path) as f:
                    tx_data = json.load(f)

                records = extract_from_transaction(tx_data)
                for rec in records:
                    out_f.write(json.dumps(rec) + "\n")
                    count += 1

            except Exception as e:
                print(f"Error processing {file_path}: {e}")

    print(f"Done. Extracted {count} trade records to {args.output}")


if __name__ == "__main__":
    main()