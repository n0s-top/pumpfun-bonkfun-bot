"""Verify the free Mako collector decodes only successful SOL-quoted trades."""

from __future__ import annotations

import base64
import json
import struct
import sys
from datetime import UTC, datetime
from pathlib import Path

from solders.pubkey import Pubkey

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from tools.collect_mako import (  # noqa: E402
    DEFAULT_WSS_ENDPOINT,
    SOL_QUOTE_MINT,
    _notification_records,
)
from utils.idl_parser import IDLParser  # noqa: E402

failures: list[str] = []


def check(name: str, got: object, want: object) -> None:
    passed = got == want
    if not passed:
        failures.append(name)
    print(f"{'PASS' if passed else 'FAIL'} {name}: got={got!r} want={want!r}")


def _encoded_value(idl: IDLParser, type_spec: object, value: object) -> bytes:
    if type_spec == "pubkey":
        return bytes(Pubkey.from_string(str(value)))
    if type_spec == "string":
        encoded = str(value).encode("utf-8")
        return struct.pack("<I", len(encoded)) + encoded
    if type_spec == "bool":
        return struct.pack("<?", bool(value))
    if isinstance(type_spec, str) and type_spec in {
        "u64",
        "i64",
        "u32",
        "u16",
        "u8",
    }:
        fmt = {"u64": "<Q", "i64": "<q", "u32": "<I", "u16": "<H", "u8": "<B"}[
            type_spec
        ]
        return struct.pack(fmt, int(value))
    if isinstance(type_spec, dict) and "vec" in type_spec:
        items = value if isinstance(value, list) else []
        return struct.pack("<I", len(items)) + b"".join(
            _encoded_value(idl, type_spec["vec"], item) for item in items
        )
    if isinstance(type_spec, dict) and "defined" in type_spec:
        defined = type_spec["defined"]
        name = defined["name"] if isinstance(defined, dict) else defined
        definition = idl.types[name]["type"]
        if definition["kind"] == "struct" and isinstance(value, dict):
            return b"".join(
                _encoded_value(idl, field["type"], value[field["name"]])
                for field in definition["fields"]
            )
    raise AssertionError(type_spec)


def _trade_log(
    idl: IDLParser,
    overrides: dict[str, object],
    *,
    malformed_vector: bool = False,
) -> str:
    trade_type = idl.types["TradeEvent"]["type"]
    fields = trade_type["fields"]
    data = bytearray(idl.get_event_discriminators()["TradeEvent"])
    for field in fields:
        name = field["name"]
        type_spec = field["type"]
        if name in overrides:
            value = overrides[name]
        elif type_spec == "pubkey":
            value = str(Pubkey.default())
        elif type_spec == "string":
            value = ""
        elif type_spec == "bool":
            value = False
        elif isinstance(type_spec, dict) and "vec" in type_spec:
            value = []
        else:
            value = 0
        if malformed_vector and name == "shareholders":
            data.extend(b"\xff\xff\xff\xff")
            continue
        data.extend(_encoded_value(idl, type_spec, value))
    return "Program data: " + base64.b64encode(data).decode("ascii")


idl = IDLParser(str(PROJECT_ROOT / "idl" / "pump_fun_idl.json"))
mint = "So11111111111111111111111111111111111111112"
user = "Vote111111111111111111111111111111111111111"
timestamp = 1_764_590_400
sol_trade = _trade_log(
    idl,
    {
        "mint": mint,
        "user": user,
        "quote_mint": SOL_QUOTE_MINT,
        "quote_amount": 500_000_000,
        "token_amount": 1_000_000_000,
        "is_buy": True,
        "timestamp": timestamp,
        "shareholders": [{"address": user, "share_bps": 10_000}],
        "real_quote_reserves": 123_456_789,
        "real_token_reserves": 987,
    },
)
non_sol_trade = _trade_log(
    idl,
    {
        "mint": mint,
        "user": user,
        "quote_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "quote_amount": 500_000_000,
        "token_amount": 1_000_000_000,
        "is_buy": False,
        "timestamp": timestamp,
    },
)
notification = {
    "context": {"slot": 123},
    "value": {
        "err": None,
        "signature": "test-signature",
        "logs": [sol_trade, non_sol_trade, "Program data: !not-base64!"],
    },
}
records, non_sol_count = _notification_records(idl, notification)
decoded_sol = idl.decode_event_data(
    base64.b64decode(sol_trade.removeprefix("Program data: ")), "TradeEvent"
)
check("one SOL-quoted trade decoded", len(records), 1)
check("non-SOL trade filtered", non_sol_count, 1)
check(
    "IDL vector and trailing fields decoded",
    (
        decoded_sol["fields"].get("shareholders"),
        decoded_sol["fields"].get("quote_amount"),
        decoded_sol["fields"].get("real_quote_reserves"),
    )
    if decoded_sol
    else None,
    ([{"address": user, "share_bps": 10_000}], 500_000_000, 123_456_789),
)
malformed_trade = _trade_log(idl, {"mint": mint}, malformed_vector=True)
malformed_records, _ = _notification_records(
    idl,
    {
        "context": {"slot": 123},
        "value": {
            "err": None,
            "signature": "malformed-signature",
            "logs": [malformed_trade],
        },
    },
)
check("oversized IDL vector rejected", malformed_records, [])
event = records[0]["event"] if records else {}
check("wallet included", event.get("user"), user)
check("buy side included", event.get("txType"), "buy")
check("price is SOL per token", event.get("price"), 0.0005)
check(
    "chain timestamp used",
    event.get("timestamp"),
    datetime.fromtimestamp(timestamp, UTC).isoformat(),
)
check("real SOL reserves included", event.get("real_sol_reserves"), 123_456_789)
check(
    "signature and slot included",
    (event.get("signature"), event.get("slot")),
    ("test-signature", 123),
)
check(
    "Mako JSONL record round-trips",
    json.loads(json.dumps(records[0]))["type"] if records else None,
    "token_trade",
)

failed = {
    **notification,
    "value": {**notification["value"], "err": {"InstructionError": [0, "Custom"]}},
}
check("failed transaction excluded", _notification_records(idl, failed), ([], 0))
check(
    "public endpoint needs no provider key",
    DEFAULT_WSS_ENDPOINT,
    "wss://api.mainnet-beta.solana.com",
)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
