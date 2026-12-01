from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import aiohttp

from quant.core.data import Trade
from quant.market_data.manager import MarketDataAdapter, MarketDataConfig


class BaseRESTAdapter(MarketDataAdapter):
    def __init__(
        self, config: MarketDataConfig, venue_config: Any, event_bus: Any = None
    ):
        super().__init__(config, event_bus)
        self.venue_config = venue_config
        self._session: aiohttp.ClientSession | None = None
        self._base_url = venue_config.rpc_endpoint

    async def connect(self) -> None:
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.venue_config.timeout)
        )
        await self._fetch_initial_snapshot()

    async def disconnect(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    async def _fetch_initial_snapshot(self) -> None:
        pass

    async def _get(self, endpoint: str, params: dict | None = None) -> Any:
        if not self._session:
            return None
        url = f"{self._base_url.rstrip('/')}/{endpoint.lstrip('/')}"
        try:
            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass
        return None

    async def _post(self, endpoint: str, data: dict) -> Any:
        if not self._session:
            return None
        url = f"{self._base_url.rstrip('/')}/{endpoint.lstrip('/')}"
        try:
            async with self._session.post(url, json=data) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass
        return None


class JupiterAdapter(BaseRESTAdapter):
    async def _fetch_initial_snapshot(self) -> None:
        data = await self._get(
            "quote",
            {
                "inputMint": "So11111111111111111111111111111111111111112",
                "outputMint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                "amount": "1000000000",
                "slippageBps": "50",
            },
        )
        if data:
            pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass


class OrcaAdapter(BaseRESTAdapter):
    async def _fetch_initial_snapshot(self) -> None:
        pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass


class RaydiumAdapter(BaseRESTAdapter):
    async def _fetch_initial_snapshot(self) -> None:
        pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass


class PhoenixAdapter(BaseRESTAdapter):
    async def _fetch_initial_snapshot(self) -> None:
        pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass


class DriftAdapter(BaseRESTAdapter):
    async def _fetch_initial_snapshot(self) -> None:
        pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass


class MockAdapter(MarketDataAdapter):
    def __init__(
        self, config: MarketDataConfig, venue_config: Any, event_bus: Any = None
    ):
        super().__init__(config, event_bus)
        self.venue_config = venue_config
        self._mid_price = Decimal("100")

    async def connect(self) -> None:
        bids = [
            (self._mid_price - Decimal(str(i * 0.01)), Decimal("10"))
            for i in range(1, 11)
        ]
        asks = [
            (self._mid_price + Decimal(str(i * 0.01)), Decimal("10"))
            for i in range(1, 11)
        ]
        self._update_orderbook(bids, asks, time.time())

    async def disconnect(self) -> None:
        pass

    async def subscribe_orderbook(self) -> None:
        pass

    async def subscribe_trades(self) -> None:
        pass

    async def subscribe_funding_rate(self) -> None:
        pass

    async def simulate_tick(self) -> None:
        import random

        change = Decimal(str(random.uniform(-0.5, 0.5)))
        self._mid_price = max(Decimal("1"), self._mid_price + change)
        bids = [
            (self._mid_price - Decimal(str(i * 0.01)), Decimal("10"))
            for i in range(1, 11)
        ]
        asks = [
            (self._mid_price + Decimal(str(i * 0.01)), Decimal("10"))
            for i in range(1, 11)
        ]
        self._update_orderbook(bids, asks, time.time())

        from quant.core.data import Side

        side = Side.BUY if random.random() > 0.5 else Side.SELL
        price = self._mid_price + (
            Decimal("0.01") if side == Side.BUY else Decimal("-0.01")
        )
        trade = Trade(
            symbol=self.config.symbol,
            venue=self.config.venue,
            side=side,
            price=price,
            size=Decimal(str(random.uniform(0.1, 5))),
            timestamp=time.time(),
        )
        self._add_trade(trade)
