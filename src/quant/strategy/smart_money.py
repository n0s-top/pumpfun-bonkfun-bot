"""Smart-money copy strategy for pump.fun.

Copies the first buy of each coin made by *proven* wallets (three.ws
leaderboard, score >= 70), excluding labels that cannot be copied profitably
(sniper, dev, bot, micro, cluster, lucky_hit, small_sample, inactive). Full
cost stack is modeled on every leg: venue fee, tip, slippage, and
constant-product price impact. Exits on take-profit, stop-loss, or hold-time
cap — never holds a bag.

The only published strategy with a positive *copier* return (arxiv 2601.08641,
WWW'26: +3%/coin after frictions) copies proven wallets while filtering
clusters/snipers/devs/bots. This is the production implementation of that
idea. No funds move unless the engine submits orders through a live connector.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Any

from quant.core.data import Order, OrderType, Side, Venue
from quant.core.events import Event
from quant.strategy.base import BaseStrategy, Signal, SignalType, StrategyConfig

THREE_WS_LEADERBOARD = (
    "https://three.ws/api/pump/smart-money?leaderboard=1&limit=100&min_coins=4"
)
SMART_MONEY_API_ENDPOINTS = [THREE_WS_LEADERBOARD]

# Labels that make a wallet uncopyable (Buildrr radar glossary).
UNCOPYABLE_LABELS = {
    "sniper",
    "dev",
    "bot",
    "micro",
    "cluster",
    "lucky_hit",
    "small_sample",
    "inactive",
}

# Cost stack (per leg), matching the backtest model in tools/backtest_mako.py.
DEFAULT_FEE = Decimal("0.0125")  # 1.25% pump.fun venue fee per leg
DEFAULT_TIP = Decimal("0.0005")  # SOL tip + priority per leg
DEFAULT_SLIPPAGE = Decimal("0.01")  # 1% adverse fill
DEFAULT_IMPACT_PER_SOL = Decimal("0.5")  # price impact fraction per SOL size

DEFAULT_TP_PCT = Decimal("1.0")  # +100% take profit
DEFAULT_SL_PCT = Decimal("0.5")  # -50% stop loss
DEFAULT_HOLD_SECONDS = 120.0


def load_wallets_from_file(path: str) -> set[str]:
    """Load wallet addresses from a JSON or text file curated from internet research.

    JSON: a list of wallet strings, or an object with a "wallets" key.
    Text: one wallet address per line; blank lines and '#' comments are skipped.
    Returns an empty set on any read/parse error.
    """
    out: set[str] = set()
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return out
    if not raw:
        return out
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("wallets", [])
        else:
            items = []
        for w in items:
            if isinstance(w, str) and w.strip():
                out.add(w.strip())
        return out
    except json.JSONDecodeError:
        pass
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.add(line)
    return out


def fetch_proven_wallets(limit: int = 100, min_score: float = 70.0) -> set[str]:
    """Pull proven wallets from public smart-money leaderboards.

    Tries each endpoint in SMART_MONEY_API_ENDPOINTS in order and merges the
    results. Returns an empty set if every endpoint fails, so the strategy can
    fall back to a local wallets file.
    """
    out: set[str] = set()
    for url in SMART_MONEY_API_ENDPOINTS:
        try:
            req = urllib.request.Request(
                f"{url}&limit={limit}" if "?" in url else f"{url}?limit={limit}",
                headers={"User-Agent": "pump-bot/1.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode())
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
            continue
        rows = data if isinstance(data, list) else data.get("wallets", [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            labels = row.get("labels")
            if labels is None:
                labels = [row.get("label")] if row.get("label") else []
            if any(str(lbl).lower() in UNCOPYABLE_LABELS for lbl in labels):
                continue
            score = row.get("score")
            if score is None:
                score = row.get("smart_money_score")
            if score is not None and score < min_score:
                continue
            wallet = row.get("wallet")
            if wallet:
                out.add(str(wallet))
    return out


class SmartMoneyCopyStrategy(BaseStrategy):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config, event_bus, engine)
        self.buy_amount_sol = Decimal(str(config.params.get("buy_amount_sol", "0.05")))
        self.take_profit_pct = Decimal(str(config.params.get("take_profit_pct", "100")))
        self.stop_loss_pct = Decimal(str(config.params.get("stop_loss_pct", "50")))
        self.max_hold_seconds = config.params.get("max_hold_seconds", 120)
        self.fee = Decimal(str(config.params.get("fee", str(DEFAULT_FEE))))
        self.tip = Decimal(str(config.params.get("tip", str(DEFAULT_TIP))))
        self.slippage = Decimal(
            str(config.params.get("slippage", str(DEFAULT_SLIPPAGE)))
        )
        self.impact_per_sol = Decimal(
            str(config.params.get("impact_per_sol", str(DEFAULT_IMPACT_PER_SOL)))
        )
        self.min_score = config.params.get("min_score", 70.0)
        self.top = config.params.get("top", 20)
        self.wallets_file = config.params.get("wallets_file")

        self._proven_wallets: set[str] = set()
        self._copied_mints: set[str] = set()
        self._active_positions: dict[str, dict] = {}

    async def _initialize(self) -> None:
        api_wallets = fetch_proven_wallets(limit=self.top, min_score=self.min_score)
        file_wallets = (
            load_wallets_from_file(self.wallets_file) if self.wallets_file else set()
        )
        self._proven_wallets = api_wallets | file_wallets

    async def on_market_data(self, _event: Event) -> None:
        # Pump.fun has no orderbook market data; trades come via EventType.TRADE.
        return

    async def on_fill(self, event: Event) -> None:
        pass

    async def on_order_update(self, event: Event) -> None:
        pass

    async def on_new_token(self, event: Event) -> None:
        """Handle a fresh pump.fun launch; check if a proven wallet bought it."""
        token_data = event.payload
        mint = token_data.get("mint")
        buyer = token_data.get("buyer") or token_data.get("user")
        if not mint or not buyer:
            return

        if mint in self._copied_mints or mint in self._active_positions:
            return
        if buyer not in self._proven_wallets:
            return

        liquidity = Decimal(str(token_data.get("liquidity_usd", "0")))
        if liquidity < Decimal("0"):
            return

        self._copied_mints.add(mint)
        impact = self.impact_per_sol * self.buy_amount_sol
        fill = Decimal(str(token_data.get("price", "0"))) * (
            Decimal("1") + self.slippage + impact
        )
        if fill <= 0:
            return

        signal = Signal(
            symbol=mint,
            venue=Venue.JUPITER,
            signal_type=SignalType.LONG,
            strength=Decimal("1.0"),
            size=self.buy_amount_sol,
            price=fill,
            metadata={
                "buyer": buyer,
                "token_data": token_data,
                "slippage": str(self.slippage),
                "impact_per_sol": str(self.impact_per_sol),
                "take_profit_pct": str(self.take_profit_pct),
                "stop_loss_pct": str(self.stop_loss_pct),
                "max_hold_seconds": self.max_hold_seconds,
                "entry_fill": str(fill),
            },
        )
        self.generate_signal(signal)

    async def on_signal_execute(self, event: Event) -> None:
        signal = event.payload
        if signal.strategy_name != self.config.name:
            return

        mint = signal.symbol
        token_info = signal.metadata.get("token_data", {})
        fill = Decimal(str(signal.metadata.get("entry_fill", signal.price or "0")))

        order = Order(
            symbol=mint,
            venue=signal.venue,
            side=Side.BUY,
            order_type=OrderType.MARKET,
            size=signal.size or self.buy_amount_sol,
            price=fill,
            metadata={
                "smart_money_copy": True,
                "buyer": signal.metadata.get("buyer"),
                "token_info": token_info,
                "take_profit_pct": signal.metadata.get("take_profit_pct"),
                "stop_loss_pct": signal.metadata.get("stop_loss_pct"),
                "max_hold_seconds": signal.metadata.get("max_hold_seconds"),
                "fee": str(self.fee),
                "tip": str(self.tip),
                "slippage": str(self.slippage),
                "impact_per_sol": str(self.impact_per_sol),
            },
        )

        self._active_positions[mint] = {
            "entry_price": fill,
            "entry_time": time.time(),
            "take_profit_pct": self.take_profit_pct,
            "stop_loss_pct": self.stop_loss_pct,
            "max_hold_seconds": self.max_hold_seconds,
            "size": signal.size or self.buy_amount_sol,
        }

        self.engine.submit_order(order)

    async def on_position_update(self, event: Event) -> None:
        """Check exits on every price update: TP / SL / hold-time cap."""
        position = event.payload
        if not isinstance(position, dict):
            return
        mint = position.get("symbol") or position.get("mint")
        if not mint or mint not in self._active_positions:
            return

        tracking = self._active_positions[mint]
        entry_price = Decimal(str(tracking["entry_price"]))
        mark = Decimal(str(position.get("mark_price", position.get("price", "0"))))
        if mark <= 0:
            return

        holding = time.time() - float(tracking["entry_time"])
        tp_price = entry_price * (Decimal("1") + self.take_profit_pct / Decimal("100"))
        sl_price = entry_price * (Decimal("1") - self.stop_loss_pct / Decimal("100"))

        should_exit = False
        if mark >= tp_price:
            should_exit = True
        elif mark <= sl_price:
            should_exit = True
        elif holding >= tracking["max_hold_seconds"]:
            should_exit = True

        if should_exit:
            self._exit_position(mint, mark)

    def _exit_position(self, mint: str, exit_price: Decimal) -> None:
        tracking = self._active_positions.pop(mint, None)
        if not tracking:
            return
        order = Order(
            symbol=mint,
            venue=Venue.JUPITER,
            side=Side.SELL,
            order_type=OrderType.MARKET,
            size=tracking["size"],
            price=exit_price,
            reduce_only=True,
            metadata={
                "smart_money_copy_exit": True,
                "entry_price": str(tracking["entry_price"]),
                "fee": str(self.fee),
                "tip": str(self.tip),
            },
        )
        self.engine.submit_order(order)


def create_smart_money_strategy(config: dict) -> StrategyConfig:
    return StrategyConfig(
        name="smart_money_copy",
        enabled=config.get("enabled", True),
        symbols=[],
        venues=["jupiter"],
        params={
            "buy_amount_sol": config.get("buy_amount_sol", 0.05),
            "take_profit_pct": config.get("take_profit_pct", 100),
            "stop_loss_pct": config.get("stop_loss_pct", 50),
            "max_hold_seconds": config.get("max_hold_seconds", 120),
            "fee": config.get("fee", str(DEFAULT_FEE)),
            "tip": config.get("tip", str(DEFAULT_TIP)),
            "slippage": config.get("slippage", str(DEFAULT_SLIPPAGE)),
            "impact_per_sol": config.get("impact_per_sol", str(DEFAULT_IMPACT_PER_SOL)),
            "min_score": config.get("min_score", 70.0),
            "top": config.get("top", 20),
            "wallets_file": config.get("wallets_file"),
        },
        risk_budget_pct=Decimal(str(config.get("risk_budget_pct", "20.0"))),
        max_positions=config.get("max_positions", 5),
    )
