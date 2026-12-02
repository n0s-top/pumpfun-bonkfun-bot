#!/usr/bin/env python3
"""Download bounded Pump.fun trade history from Bitquery into Mako JSONL.

The script sends read-only GraphQL requests and may consume Bitquery credits.
It only imports SOL-quoted bonding-curve trades; it never submits transactions.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

BITQUERY_GRAPHQL_URL = "https://streaming.bitquery.io/graphql"
PUMP_FUN_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
WSOL_MINT = "So11111111111111111111111111111111111111112"
DEFAULT_OUTPUT = "rec_bitquery_30d.jsonl"
DEFAULT_PAGE_SIZE = 5_000
MAX_PAGE_SIZE = 25_000
MAX_DAYS = 30
REQUEST_TIMEOUT_SECONDS = 180
MAX_REQUEST_ATTEMPTS = 5
HTTP_TOO_MANY_REQUESTS = 429
HTTP_SERVER_ERROR_MIN = 500
HTTP_SERVER_ERROR_MAX = 600
MAX_BACKOFF_SECONDS = 30


class BitqueryError(Exception):
    """A bounded request or response error from Bitquery."""

    def __init__(self, message: str) -> None:
        super().__init__(message)

    @classmethod
    def http_status(cls, status: int) -> BitqueryError:
        return cls(f"Bitquery request failed with HTTP {status}")

    @classmethod
    def unreachable(cls) -> BitqueryError:
        return cls("Could not reach Bitquery")

    @classmethod
    def invalid_response(cls, detail: str) -> BitqueryError:
        return cls(f"Bitquery response {detail}")

    @classmethod
    def graphql(cls, detail: str) -> BitqueryError:
        return cls(f"Bitquery GraphQL error: {detail}")

    @classmethod
    def retries_exhausted(cls) -> BitqueryError:
        return cls("Bitquery request retries exhausted")


@dataclass(frozen=True)
class DownloadOptions:
    output: Path
    start: datetime
    end: datetime
    page_size: int
    max_pages: int
    chunk_hours: int = 6
    overwrite: bool = False


def build_query(page_size: int, offset: int) -> str:
    """Build a fixed-window query so offset pagination stays bounded.

    The time window is passed as ``$start``/``$end`` variables. The DateTime
    scalar validates both literals and variable values as RFC3339, so the
    window uses ``YYYY-MM-DDTHH:MM:SSZ`` (no fractional seconds, no offset).
    """
    return f"""
query PumpFunTradeHistory($start: DateTime, $end: DateTime) {{
  Trading {{
    Trades(
      where: {{
        Pair: {{
          Market: {{
            Network: {{ is: "Solana" }}
            Program: {{ is: "{PUMP_FUN_PROGRAM}" }}
          }}
        }}
        Block: {{ Time: {{ since: $start, till: $end }} }}
      }}
      orderBy: [{{ ascending: Block_Time }}, {{ ascending: TradeIndex }}]
      limit: {{ count: {page_size}, offset: {offset} }}
    ) {{
      Block {{ Time }}
      Side
      Price
      Amounts {{ Base Quote }}
      Trader {{ Address }}
      TransactionHeader {{ Hash }}
      TradeIndex
      Pair {{
        Market {{ Program }}
        Token {{ Address }}
        QuoteToken {{ Address Symbol IsNative }}
      }}
    }}
  }}
}}
"""


def normalize_trade(row: dict[str, Any]) -> dict[str, Any] | None:
    """Map one Bitquery SOL-quoted trade into the existing Mako JSONL shape."""
    pair = row.get("Pair") or {}
    market = pair.get("Market") or {}
    if market.get("Program") != PUMP_FUN_PROGRAM:
        return None
    quote = pair.get("QuoteToken") or {}
    quote_symbol = str(quote.get("Symbol") or "").upper()
    quote_address = quote.get("Address")
    if not (
        quote_address == WSOL_MINT
        or quote_symbol in {"SOL", "WSOL"}
        or (quote.get("IsNative") is True and quote_symbol == "SOL")
    ):
        return None

    token = pair.get("Token") or {}
    trader = row.get("Trader") or {}
    transaction = row.get("TransactionHeader") or {}
    block = row.get("Block") or {}
    mint = token.get("Address")
    user = trader.get("Address")
    signature = transaction.get("Hash")
    side = str(row.get("Side") or "").lower()
    timestamp = block.get("Time")

    try:
        price = float(row.get("Price"))
        parsed_time = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if (
        not mint
        or not user
        or not signature
        or side not in {"buy", "sell"}
        or not math.isfinite(price)
        or price <= 0
        or parsed_time.tzinfo is None
    ):
        return None

    amounts = row.get("Amounts") or {}
    event: dict[str, Any] = {
        "mint": str(mint),
        "price": price,
        "txType": side,
        "timestamp": parsed_time.astimezone(UTC).isoformat(),
        "user": str(user),
        "signature": str(signature),
        "quote_mint": quote_address,
    }
    for source, target in (("Base", "token_amount"), ("Quote", "quote_amount")):
        value = amounts.get(source)
        if value is not None:
            event[target] = value
    return {"type": "token_trade", "event": event}


def _request_page(query: str, token: str, variables: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        BITQUERY_GRAPHQL_URL,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "pump-bot-historical-backtest/1.0",
        },
        method="POST",
    )
    for attempt in range(MAX_REQUEST_ATTEMPTS):
        try:
            with urllib.request.urlopen(  # noqa: S310 - fixed HTTPS endpoint
                request, timeout=REQUEST_TIMEOUT_SECONDS
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            retryable = error.code == HTTP_TOO_MANY_REQUESTS or (
                HTTP_SERVER_ERROR_MIN <= error.code < HTTP_SERVER_ERROR_MAX
            )
            if not retryable or attempt == MAX_REQUEST_ATTEMPTS - 1:
                raise BitqueryError.http_status(error.code) from error
            time.sleep(min(2**attempt, MAX_BACKOFF_SECONDS))
            continue
        except urllib.error.URLError as error:
            if attempt == MAX_REQUEST_ATTEMPTS - 1:
                raise BitqueryError.unreachable() from error
            time.sleep(min(2**attempt, MAX_BACKOFF_SECONDS))
            continue

        if not isinstance(payload, dict):
            raise BitqueryError.invalid_response(  # noqa: TRY003
                "not a JSON object"
            )
        errors = payload.get("errors")
        if errors:
            messages = "; ".join(
                str(item.get("message", "GraphQL error"))
                for item in errors
                if isinstance(item, dict)
            )
            raise BitqueryError.graphql(messages or "unknown error")
        if not isinstance(payload.get("data"), dict):
            raise BitqueryError.invalid_response(  # noqa: TRY003
                "missing GraphQL data"
            )
        return payload["data"]
    raise BitqueryError.retries_exhausted()


def _trade_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        rows = data["Trading"]["Trades"]
    except (KeyError, TypeError) as error:
        raise BitqueryError.invalid_response(  # noqa: TRY003
            "missing Trading.Trades"
        ) from error
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise BitqueryError.invalid_response(  # noqa: TRY003
            "invalid Trading.Trades shape"
        )
    return rows


def _iter_chunks(
    start: datetime, end: datetime, chunk_hours: int
) -> list[tuple[datetime, datetime]]:
    """Split a window into contiguous sub-windows so each request stays light.

    Bitquery's backend aborts a query that scans too much history before it
    returns headers, so a wide window must be walked in bounded slices.
    """
    step = timedelta(hours=chunk_hours)
    chunks: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + step, end)
        chunks.append((cursor, nxt))
        cursor = nxt
    return chunks


def _write_rows(
    file: TextIO,
    rows: list[dict[str, Any]],
    seen: set[tuple[str, str, str, str]],
) -> int:
    """Append de-duplicated trades from one page; return how many were written."""
    written = 0
    for row in rows:
        trade = normalize_trade(row)
        if trade is None:
            continue
        event = trade["event"]
        amounts = row.get("Amounts") or {}
        dedupe_key = (
            event["signature"],
            event["user"],
            event["txType"],
            str(amounts.get("Base", "")),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        file.write(json.dumps(trade, separators=(",", ":")) + "\n")
        written += 1
    return written


def download(token: str, options: DownloadOptions) -> tuple[int, int]:
    """Write a bounded, de-duplicated data window atomically."""
    output = options.output
    if output.exists() and not options.overwrite:
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    rows_seen = rows_written = 0
    seen: set[tuple[str, str, str, str]] = set()
    completed = False
    page_cap_reached = False
    requests = 0

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temp_path = Path(file.name)
            chunks = _iter_chunks(options.start, options.end, options.chunk_hours)
            for chunk_index, (chunk_start, chunk_end) in enumerate(chunks, start=1):
                variables = {
                    "start": chunk_start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "end": chunk_end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                page = 0
                while requests < options.max_pages:
                    offset = page * options.page_size
                    query = build_query(options.page_size, offset)
                    rows = _trade_rows(_request_page(query, token, variables))
                    requests += 1
                    rows_seen += len(rows)
                    rows_written += _write_rows(file, rows, seen)
                    print(
                        f"chunk={chunk_index}/{len(chunks)} "
                        f"page={page + 1} fetched={len(rows)} "
                        f"written={rows_written} requests={requests}/{options.max_pages}"
                    )
                    if len(rows) < options.page_size:
                        break
                    page += 1
                if requests >= options.max_pages:
                    page_cap_reached = True
                    break

        temp_path.replace(output)
        completed = True
    finally:
        if not completed and temp_path is not None:
            temp_path.unlink(missing_ok=True)
    if page_cap_reached:
        print(
            "Reached --max-pages; more records may remain. "
            "Increase the cap to continue the same bounded time window."
        )
    return rows_seen, rows_written


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download bounded Bitquery Pump.fun history as Mako JSONL"
    )
    parser.add_argument("--output", type=Path, default=Path(DEFAULT_OUTPUT))
    parser.add_argument("--days", type=int, default=MAX_DAYS)
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument(
        "--max-pages",
        type=int,
        required=True,
        help="Required cap on requests and returned rows; each page uses Bitquery credits",
    )
    parser.add_argument(
        "--token-env",
        default="BITQUERY_ACCESS_TOKEN",
        help="Environment variable holding the Bitquery bearer token",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--chunk-hours",
        type=int,
        default=6,
        help="Width of each time slice; smaller values avoid Bitquery's query deadline",
    )
    args = parser.parse_args()

    if not 1 <= args.days <= MAX_DAYS:
        parser.error(f"--days must be between 1 and {MAX_DAYS}")
    if not 1 <= args.page_size <= MAX_PAGE_SIZE:
        parser.error(f"--page-size must be between 1 and {MAX_PAGE_SIZE}")
    if args.max_pages < 1:
        parser.error("--max-pages must be at least 1")
    if args.chunk_hours < 1:
        parser.error("--chunk-hours must be at least 1")
    token = os.environ.get(args.token_env)
    if not token:
        parser.error(
            f"Set the {args.token_env} environment variable; do not pass the token "
            "on the command line"
        )

    end = datetime.now(UTC)
    start = end - timedelta(days=args.days)
    print(
        "Read-only Bitquery queries may consume account credits. "
        f"Request cap: {args.max_pages} x {args.page_size} rows."
    )
    seen, written = download(
        token,
        DownloadOptions(
            output=args.output,
            start=start,
            end=end,
            page_size=args.page_size,
            max_pages=args.max_pages,
            chunk_hours=args.chunk_hours,
            overwrite=args.overwrite,
        ),
    )
    print(f"Saved {written} unique SOL-quoted trades (fetched {seen}) to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
