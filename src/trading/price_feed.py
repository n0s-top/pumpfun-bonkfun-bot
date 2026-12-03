"""Live marks pushed by the listener, so an exit need not wait for a price poll.

The copy trader decodes every pump.fun ``TradeEvent`` already. Feeding those
prices to the position manager turns a 10-second poll into an event-driven
mark: a take-profit or trailing stop is evaluated on the trade that moved the
price, not up to ten seconds later. The RPC read stays as the fallback for a
coin that stops trading.

Only mints with an open position are stored, so a busy launch feed does not
grow an unbounded map.
"""

from __future__ import annotations

import asyncio
import math
from time import monotonic


class PriceFeed:
    """Latest trade price per watched mint, with a wake-up per update."""

    def __init__(self) -> None:
        self._prices: dict[str, float] = {}
        self._versions: dict[str, int] = {}
        self._updated_at: dict[str, float] = {}
        self._events: dict[str, asyncio.Event] = {}
        self._watched: set[str] = set()
        self._source_sold: set[str] = set()

    def watch(self, mint: str) -> None:
        """Start keeping marks for a mint; its history starts empty."""
        self._watched.add(mint)

    def unwatch(self, mint: str) -> None:
        """Forget a mint and every mark kept for it."""
        self._watched.discard(mint)
        self._prices.pop(mint, None)
        self._versions.pop(mint, None)
        self._updated_at.pop(mint, None)
        self._source_sold.discard(mint)
        event = self._events.pop(mint, None)
        if event is not None:
            event.set()

    def is_watched(self, mint: str) -> bool:
        return mint in self._watched

    def update(self, mint: str, price: float, *, source_sell: bool = False) -> bool:
        """Record a trade price; True when the mint is watched and the price is usable.

        A source sell is recorded even when its price is unusable: the exit is
        a risk signal, not a mark.
        """
        if mint not in self._watched:
            return False
        if source_sell:
            self._source_sold.add(mint)
        if not math.isfinite(price) or price <= 0:
            return False
        self._prices[mint] = price
        self._versions[mint] = self._versions.get(mint, 0) + 1
        self._updated_at[mint] = monotonic()
        event = self._events.get(mint)
        if event is None:
            event = asyncio.Event()
            self._events[mint] = event
        event.set()
        return True

    def version(self, mint: str) -> int:
        """How many usable marks this mint has had; a waiting caller passes it back."""
        return self._versions.get(mint, 0)

    def latest(self, mint: str) -> float | None:
        return self._prices.get(mint)

    def mark_age_seconds(self, mint: str) -> float | None:
        """Seconds since the last mark, or None when there is none."""
        stamp = self._updated_at.get(mint)
        return None if stamp is None else monotonic() - stamp

    def source_sold(self, mint: str) -> bool:
        """Whether the copied wallet has sold since the position opened."""
        return mint in self._source_sold

    async def wait(
        self, mint: str, after_version: int, timeout: float
    ) -> tuple[float | None, int]:
        """Wait up to `timeout` for a mark newer than `after_version`.

        Returns the mark and its version, or ``(None, after_version)`` on
        timeout. A mint that is unwatched cannot produce a mark and times out.
        """
        if self._versions.get(mint, 0) > after_version:
            return self._prices.get(mint), self._versions[mint]
        if timeout <= 0:
            return None, after_version
        event = self._events.get(mint)
        if event is None:
            event = asyncio.Event()
            self._events[mint] = event
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            return None, after_version
        event.clear()
        version = self._versions.get(mint, 0)
        if version <= after_version:
            return None, after_version
        return self._prices.get(mint), version
