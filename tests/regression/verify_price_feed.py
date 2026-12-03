"""Offline verifier for listener-driven position marks (`src/trading/price_feed.py`).

No network, no wallet, no funds moved. Covers the watched-mint filter, version
tracking, the wait/wake handshake the monitor loop uses, and the source-sell
signal the copy trader sets when the copied wallet sells.

Run:
    python tests/regression/verify_price_feed.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from trading.price_feed import PriceFeed  # noqa: E402

failures = 0


def check(name: str, got, want) -> None:
    global failures
    ok = got == want
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'} {name}: got={got!r} want={want!r}")


MINT = "Mint1111111111111111111111111111111111111111"


async def main() -> None:
    feed = PriceFeed()

    # 1. An unwatched mint is ignored: a busy launch feed cannot grow the map.
    check("unwatched update ignored", feed.update(MINT, 0.5), False)
    check("unwatched has no mark", feed.latest(MINT), None)

    # 2. Watching accepts marks and advances the version.
    feed.watch(MINT)
    check("watched update accepted", feed.update(MINT, 0.5), True)
    check("latest mark", feed.latest(MINT), 0.5)
    check("version after one mark", feed.version(MINT), 1)
    check("mark is fresh", (feed.mark_age_seconds(MINT) or 1) < 1.0, True)

    # 3. A caller asks for a mark newer than the one it already saw.
    price, version = await feed.wait(MINT, 0, 0.01)
    check("wait returns the current mark", price, 0.5)
    check("wait returns its version", version, 1)
    price, version = await feed.wait(MINT, 1, 0.01)
    check("wait times out without a newer mark", price, None)
    check("timeout keeps the version", version, 1)

    # 4. An update wakes a waiting monitor instead of the poll interval.
    async def next_mark() -> tuple[float | None, int]:
        return await feed.wait(MINT, 1, 5.0)

    waiting = asyncio.create_task(next_mark())
    await asyncio.sleep(0)
    feed.update(MINT, 0.61)
    price, version = await waiting
    check("update wakes the wait", price, 0.61)
    check("woken version advances", version, 2)

    # 5. A source sell is a signal even when its price is unusable.
    check("source sell recorded despite bad price", feed.update(MINT, 0.0, source_sell=True), False)
    check("source sell recorded", feed.source_sold(MINT), True)
    check("bad price does not advance the mark", feed.latest(MINT), 0.61)
    check("bad price does not advance the version", feed.version(MINT), 2)

    # 6. Unwatching drops the mark, the version and the source-sell flag.
    feed.unwatch(MINT)
    check("unwatched is not watched", feed.is_watched(MINT), False)
    check("unwatched mark dropped", feed.latest(MINT), None)
    check("unwatched version reset", feed.version(MINT), 0)
    check("unwatched source sell dropped", feed.source_sold(MINT), False)
    check("unwatched update ignored again", feed.update(MINT, 0.7), False)


asyncio.run(main())

print()
if failures:
    print(f"{failures} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
