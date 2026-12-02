"""HTTP health check server for the trading bot.

Exposes bot status without leaking secrets: no private keys, RPC URLs or
Geyser tokens appear in responses. Endpoints:

- GET /health — liveness probe: HTTP 200 when the trader is up
- GET /status — bot state: platform, listener, positions open, session PnL,
  exit strategy, yolo/marry mode, extreme fast mode

The trader passes a callable that returns a JSON-serialisable status dict, so
this module knows nothing about trading internals and stays in the `utils`
layer.
"""

from collections.abc import Callable

from aiohttp import web


class HealthServer:
    """Minimal HTTP server exposing /health and /status for a running bot."""

    def __init__(
        self,
        host: str,
        port: int,
        status: Callable[[], dict],
    ) -> None:
        """Args:
            host: Bind address.
            port: TCP port.
            status: Callable returning a JSON-serialisable dict of bot state.
        """
        self._host = host
        self._port = port
        self._status = status
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/health", self._health)
        app.router.add_get("/status", self._status_handler)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self._host, self._port)
        await self._site.start()

    async def stop(self) -> None:
        if self._site is not None:
            await self._site.stop()
        if self._runner is not None:
            await self._runner.cleanup()

    async def _health(self, _request: web.Request) -> web.Response:
        return web.Response(text="ok", content_type="text/plain")

    async def _status_handler(self, _request: web.Request) -> web.Response:
        try:
            data = self._status()
        except Exception:  # noqa: BLE001 - status must never fail the server
            return web.json_response({"error": "status unavailable"}, status=500)
        return web.json_response(data)
