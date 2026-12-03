#!/usr/bin/env python3
"""Live smoke test for the RugCheck pre-buy check."""

import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from solders.pubkey import Pubkey

from interfaces.core import Platform, TokenInfo
from trading.checks.base import CheckContext, CheckUnavailable
from trading.checks.rugcheck import RugcheckCheck


async def main() -> None:
    mint = Pubkey.from_string("9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump")
    coin = TokenInfo(
        name="Test", symbol="TST", uri="", mint=mint, platform=Platform.PUMP_FUN
    )
    check = RugcheckCheck(max_score_normalised=40.0, timeout=5.0)
    try:
        reason = await check.check(coin, CheckContext(client=None))
        if reason:
            print(f"RugCheck result: SKIP -> {reason}")
        else:
            print("RugCheck result: PASS (coin allowed)")
    except CheckUnavailable:
        print("RugCheck: unavailable (no report yet / API down)")
    except Exception as e:  # noqa: BLE001
        print(f"RugCheck error: {type(e).__name__}: {e}")


if __name__ == "__main__":
    asyncio.run(main())