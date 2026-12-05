"""Smart-money copy trader for pump.fun: real-money integration.

Detects new pump.fun token launches via WSS logs, tracks the first buyer of
each coin from TradeEvent logs, and copies the first buy made by a *proven*
wallet (three.ws leaderboard or a local wallets file). Exits on take-profit,
stop-loss, or hold-time cap through the existing PositionManager.

No funds move unless this trader is started through bot_runner with a live
wallet and RPC endpoint.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import websockets
from solders.pubkey import Pubkey

from core.client import SolanaClient
from core.priority_fee.manager import PriorityFeeManager
from core.pubkeys import WSOL_MINT, SystemAddresses
from core.wallet import Wallet
from interfaces.core import Platform, TokenInfo
from platforms import get_platform_implementations
from trading.base import TradeResult
from trading.checks.base import CheckContext, CheckUnavailable
from trading.checks.rugcheck import RugcheckCheck
from trading.copy_sizing import plan_copy_buy
from trading.data_warehouse import (
    DataWarehouse,
    close_warehouse,
    init_warehouse,
)
from trading.flow_exit import FlowExitLimits, FlowTracker
from trading.kelly_sizing import kelly_position_size
from trading.platform_aware import PlatformAwareBuyer, PlatformAwareSeller
from trading.pnl import lamports_to_sol
from trading.position_manager import PositionManager
from trading.position_store import PositionStore
from trading.risk_engine import RiskEngine
from trading.risk_gate import pre_buy_gate
from trading.settings import TraderSettings
from trading.smart_money_history import (
    HISTORY_MAX_AGE_SECONDS,
    HISTORY_MIN_TRADES,
    CopyModel,
    walk_forward_wallets,
)
from utils.health import HealthServer
from utils.idl_parser import IDLParser
from utils.logger import get_logger

try:
    from prometheus_client import Counter, Gauge, Histogram

    METRICS_AVAILABLE = True
except ImportError:
    METRICS_AVAILABLE = False

    class Counter:  # type: ignore
        def __init__(self, *args, **kwargs):
            pass

        def inc(self, *args, **kwargs):
            pass

        def labels(self, *args, **kwargs):
            return self

    class Gauge:  # type: ignore
        def __init__(self, *args, **kwargs):
            pass

        def set(self, *args, **kwargs):
            pass

        def labels(self, *args, **kwargs):
            return self

    class Histogram:  # type: ignore
        def __init__(self, *args, **kwargs):
            pass

        def observe(self, *args, **kwargs):
            pass

        def labels(self, *args, **kwargs):
            return self


logger = get_logger(__name__)

# Pump.fun program ID
PUMP_FUN_PROGRAM = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
SOL_QUOTE_MINT = str(Pubkey.default())

# TradeEvent discriminator from pump.fun IDL
TRADE_EVENT_DISCRIMINATOR = bytes([189, 219, 127, 211, 78, 230, 97, 238])

# pump.fun mints use 6 decimals
TOKEN_DECIMALS = 6
LAMPORTS_PER_SOL = 1_000_000_000

# three.ws public leaderboard (no API key required)
THREE_WS_LEADERBOARD = (
    "https://three.ws/api/pump/smart-money?leaderboard=1&limit=100&min_coins=4"
)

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

# Prometheus metrics
if METRICS_AVAILABLE:
    METRICS_TRADES_TOTAL = Counter(
        "smart_money_trades_total",
        "Total number of trades",
        ["side", "result"],  # side: buy/sell, result: success/failed
    )
    METRICS_PNL_SOL = Counter(
        "smart_money_pnl_sol_total",
        "Total realized PnL in SOL",
        ["result"],  # win/loss
    )
    METRICS_OPEN_POSITIONS = Gauge(
        "smart_money_open_positions",
        "Number of currently open positions",
    )
    METRICS_EQUITY_SOL = Gauge(
        "smart_money_equity_sol",
        "Current wallet equity in SOL",
    )
    METRICS_SESSION_PNL_SOL = Gauge(
        "smart_money_session_pnl_sol",
        "Session realized PnL in SOL",
    )
    METRICS_BUY_LATENCY_MS = Histogram(
        "smart_money_buy_latency_ms",
        "Buy latency in milliseconds",
        buckets=[50, 100, 200, 500, 1000, 2000, 5000, 10000],
    )
    METRICS_SELL_LATENCY_MS = Histogram(
        "smart_money_sell_latency_ms",
        "Sell latency in milliseconds",
        buckets=[50, 100, 200, 500, 1000, 2000, 5000, 10000],
    )
    METRICS_BUY_SLIPPAGE = Histogram(
        "smart_money_buy_slippage",
        "Buy slippage (actual - modeled)",
        buckets=[-0.1, -0.05, -0.02, -0.01, 0, 0.01, 0.02, 0.05, 0.1, 0.2],
    )
    METRICS_SELL_SLIPPAGE = Histogram(
        "smart_money_sell_slippage",
        "Sell slippage (actual - modeled)",
        buckets=[-0.1, -0.05, -0.02, -0.01, 0, 0.01, 0.02, 0.05, 0.1, 0.2],
    )
    METRICS_CLUSTER_EXPOSURE = Gauge(
        "smart_money_cluster_exposure_sol",
        "Cluster exposure in SOL",
        ["cluster_type"],  # creator, wallet_cluster, metadata_cluster
    )
    METRICS_RISK_BLOCKED = Counter(
        "smart_money_risk_blocked_total",
        "Number of trades blocked by risk engine",
        ["reason"],
    )
    METRICS_WALLET_SCORE = Gauge(
        "smart_money_wallet_score",
        "Wallet score (0-100)",
        ["wallet"],
    )
else:
    METRICS_TRADES_TOTAL = METRICS_PNL_SOL = METRICS_OPEN_POSITIONS = None
    METRICS_EQUITY_SOL = METRICS_SESSION_PNL_SOL = None
    METRICS_BUY_LATENCY_MS = METRICS_SELL_LATENCY_MS = None
    METRICS_BUY_SLIPPAGE = METRICS_SELL_SLIPPAGE = None
    METRICS_CLUSTER_EXPOSURE = METRICS_RISK_BLOCKED = METRICS_WALLET_SCORE = None

# Cost stack (per leg), matching tools/backtest_mako.py
DEFAULT_FEE = Decimal("0.0125")
DEFAULT_TIP = Decimal("0.0005")
DEFAULT_SLIPPAGE = Decimal("0.01")
DEFAULT_IMPACT_PER_SOL = Decimal("0.5")

DEFAULT_TP_PCT = Decimal("1.0")  # +100% take profit
DEFAULT_SL_PCT = Decimal("0.5")  # -50% stop loss
DEFAULT_HOLD_SECONDS = 120.0
DEFAULT_MAX_ENTRY_RUNUP_PCT = 0.5
WALLET_MAX_INACTIVE_SECONDS = 7 * 24 * 60 * 60

# Position sizing: score/100 multiplier, clamped [0.5, 1.5]
SCORE_MIN_MULTIPLIER = 0.5
SCORE_MAX_MULTIPLIER = 1.5
# Cooldown (seconds) before copying the same wallet again
WALLET_COPY_COOLDOWN_SECONDS = 300.0

WEBSOCKET_MAX_MESSAGE_BYTES = 32 * 1024 * 1024


def normalize_mint(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def load_wallets_from_file(path: str) -> set[str]:
    """Load wallet addresses from a JSON or text file curated from internet research."""
    out: set[str] = set()
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
    except (OSError, UnicodeDecodeError) as e:
        logger.warning(f"Could not load smart-money wallet file {path}: {e}")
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
                try:
                    out.add(str(Pubkey.from_string(w.strip())))
                except (TypeError, ValueError):
                    out.add(w.strip())
        return out
    except json.JSONDecodeError:
        pass
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            out.add(str(Pubkey.from_string(line)))
        except (TypeError, ValueError):
            out.add(line)
    return out


def fetch_proven_wallets(limit: int = 100, min_score: float = 70.0) -> set[str]:
    """Pull recent, proven wallets from the public smart-money leaderboard."""
    out: set[str] = set()
    try:
        url = (
            "https://three.ws/api/pump/smart-money"
            f"?leaderboard=1&limit={max(limit, 1)}&min_coins=4"
        )
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "pump-bot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
        return out
    rows = data if isinstance(data, list) else data.get("wallets", [])
    now = datetime.now().timestamp()
    for row in rows:
        if not isinstance(row, dict):
            continue
        labels = row.get("labels")
        if labels is None:
            labels = [row.get("label")] if row.get("label") else []
        if any(str(label).lower() in UNCOPYABLE_LABELS for label in labels):
            continue
        score = row.get("score")
        if score is None:
            score = row.get("smart_money_score")
        if score is not None and score < min_score:
            continue
        last_active = row.get("last_active_at")
        if last_active is not None:
            if not isinstance(last_active, str):
                continue
            try:
                active_at = datetime.fromisoformat(last_active.replace("Z", "+00:00"))
            except ValueError:
                continue
            if active_at.tzinfo is None or now - active_at.timestamp() > (
                WALLET_MAX_INACTIVE_SECONDS
            ):
                continue
        wallet = row.get("wallet")
        if wallet:
            out.add(str(wallet))
    return out


def _price_sol_per_token(sol_amount: int, token_amount: int) -> float | None:
    """SOL per token from a TradeEvent's raw amounts."""
    if token_amount <= 0 or sol_amount <= 0:
        return None
    sol = sol_amount / LAMPORTS_PER_SOL
    tokens = token_amount / (10**TOKEN_DECIMALS)
    if tokens <= 0:
        return None
    return sol / tokens


def _trade_event_price(fields: dict[str, object]) -> float | None:
    """Price a trade only when its quote asset is native SOL."""
    if str(fields.get("quote_mint")) != SOL_QUOTE_MINT:
        return None
    try:
        quote_amount = int(fields.get("quote_amount", fields.get("sol_amount", 0)))
        token_amount = int(fields.get("token_amount", 0))
    except (TypeError, ValueError):
        return None
    return _price_sol_per_token(quote_amount, token_amount)


def should_copy_wallet_buy(
    mint: str,
    wallet: str,
    *,
    is_buy: bool,
    proven_wallets: set[str],
    learned_wallets: set[str],
    copied_mints: set[str],
) -> bool:
    return (
        is_buy
        and mint not in copied_mints
        and (wallet in proven_wallets or wallet in learned_wallets)
    )


def copy_signal_block_reason(
    *,
    wallet: str,
    creator_wallets: set[str],
    launch_slot: int | None,
    signal_slot: int | None,
    reference_price: float | None,
    signal_price: float,
    max_entry_runup_pct: float,
) -> str | None:
    """Return why a copy signal is blocked by launch or timing risk."""
    if wallet in creator_wallets:
        return "source wallet is the token creator"
    if launch_slot is not None and signal_slot == launch_slot:
        return "source buy landed in the token's creation slot"
    if (
        reference_price is None
        or reference_price <= 0
        or not math.isfinite(reference_price)
        or signal_price <= 0
        or not math.isfinite(signal_price)
    ):
        return "missing a valid reference price"
    if signal_price > reference_price * (1 + max_entry_runup_pct):
        return "price has exceeded the allowed run-up"
    return None


class SmartMoneyCopyTrader:
    """Copy proven wallets' first buys on pump.fun, exit on TP/SL/hold-cap."""

    def __init__(
        self,
        settings: TraderSettings,
        proven_wallets: set[str],
        wallets_file: str | None = None,
        refresh_seconds: float = 300.0,
        top: int = 100,
        min_score: float = 70.0,
        auto_discover: bool = True,
        history_file: str | None = None,
        max_entry_runup_pct: float = DEFAULT_MAX_ENTRY_RUNUP_PCT,
        min_liquidity_sol: float = 0.0,
        max_open_positions: int | None = 1,
        cooldown_seconds: float = WALLET_COPY_COOLDOWN_SECONDS,
        max_daily_loss_sol: float | None = None,
        wallet_score_multiplier: bool = True,
        auto_update_file: bool = True,
    ):
        if (
            isinstance(max_entry_runup_pct, bool)
            or not math.isfinite(max_entry_runup_pct)
            or max_entry_runup_pct < 0
        ):
            raise ValueError("smart_money.max_entry_runup_pct must be non-negative")
        self.settings = settings
        self.proven_wallets = set(proven_wallets)
        self.wallets_file = wallets_file
        self.history_file = history_file
        self.learned_wallets: set[str] = set()
        self.refresh_seconds = max(refresh_seconds, 30.0)
        self.top = max(top, 1)
        self.min_score = min_score
        self.auto_discover = auto_discover
        self.max_entry_runup_pct = max_entry_runup_pct
        self.min_liquidity_sol = min_liquidity_sol
        self.max_open_positions = (
            None if max_open_positions is None else max(max_open_positions, 1)
        )
        self.cooldown_seconds = max(cooldown_seconds, 0.0)
        self.max_daily_loss_sol = max_daily_loss_sol
        self.wallet_score_multiplier = wallet_score_multiplier
        self.auto_update_file = auto_update_file
        self.max_balance_usage_pct = settings.max_balance_usage_pct
        self.min_wallet_balance = settings.min_wallet_balance
        self.max_price_impact_pct = settings.smart_money_max_price_impact_pct
        self.min_size_sol = settings.smart_money_min_size_sol
        self.kelly_sizing = settings.smart_money_kelly_sizing
        self.kelly_fraction = settings.smart_money_kelly_fraction
        self.kelly_max_position_pct = settings.smart_money_kelly_max_position_pct
        self.max_per_creator_pct = settings.smart_money_max_per_creator_pct
        self.max_per_wallet_cluster_pct = (
            settings.smart_money_max_per_wallet_cluster_pct
        )
        self.max_per_metadata_cluster_pct = (
            settings.smart_money_max_per_metadata_cluster_pct
        )
        # RugCheck pre-buy gate (off by default; see docs/pre-buy-checks.md).
        self.rugcheck_enabled = settings.smart_money_rugcheck
        self._rugcheck = (
            RugcheckCheck(
                max_score_normalised=settings.smart_money_rugcheck_max_score,
                timeout=settings.smart_money_rugcheck_timeout,
            )
            if self.rugcheck_enabled
            else None
        )
        self.risk_engine = RiskEngine(
            max_daily_loss_sol=max_daily_loss_sol,
            max_drawdown_sol=settings.max_drawdown_sol,
            position_size_equity_pct=settings.position_size_equity_pct,
            max_unrealized_loss_sol=settings.max_unrealized_loss_sol,
            max_portfolio_heat_sol=settings.max_portfolio_heat_sol,
            state_file=(
                f"{settings.positions_file}.risk.json"
                if settings.positions_file
                and (
                    max_daily_loss_sol is not None
                    or settings.max_drawdown_sol is not None
                )
                else None
            ),
        )
        self._initial_balance_sol: float | None = None
        self._signal_times: dict[str, float] = {}
        self._source_wallets: dict[str, str] = {}
        self._api_wallets = set(proven_wallets)
        self._file_wallets: set[str] = set()
        self._history_wallets: set[str] = set()
        self._reputation: dict[str, dict[str, int]] = {}
        self._forward_candidates: dict[str, dict[str, object]] = {}
        self._wallet_scores: dict[str, float] = {}
        self._wallet_train_stats: dict[str, tuple[float, int]] = {}
        self._last_copy_by_wallet: dict[str, float] = {}
        self._session_realized_pnl: float = 0.0

        # Core components
        self.solana_client = SolanaClient(
            settings.rpc_endpoint, max_rps=settings.max_rps
        )
        self.wallet = Wallet(settings.private_key)
        self.priority_fee_manager = PriorityFeeManager(
            client=self.solana_client,
            enable_dynamic_fee=settings.enable_dynamic_priority_fee,
            enable_fixed_fee=settings.enable_fixed_priority_fee,
            fixed_fee=settings.fixed_priority_fee,
            extra_fee=settings.extra_priority_fee,
            hard_cap=settings.hard_cap_prior_fee,
        )

        # Platform implementations
        self.platform = Platform.PUMP_FUN
        self.platform_implementations = get_platform_implementations(
            self.platform, self.solana_client
        )

        # Buyer / seller
        self.buyer = PlatformAwareBuyer(
            self.solana_client,
            self.wallet,
            self.priority_fee_manager,
            settings.buy_amount,
            settings.buy_slippage,
            settings.max_retries,
            settings.extreme_fast_token_amount,
            settings.extreme_fast_mode,
            compute_units=settings.compute_units or {},
            quote_amounts={WSOL_MINT: settings.buy_amount},
            curve_refresh_budget=settings.curve_refresh_budget,
            trust_create_event=settings.trust_create_event,
        )
        self.seller = PlatformAwareSeller(
            self.solana_client,
            self.wallet,
            self.priority_fee_manager,
            settings.sell_slippage,
            settings.max_retries,
            compute_units=settings.compute_units or {},
        )

        # Position manager (exits: TP / SL / hold-time cap)
        self.positions = PositionManager(
            settings,
            seller=self.seller,
            solana_client=self.solana_client,
            wallet=self.wallet,
            priority_fee_manager=self.priority_fee_manager,
            platform_implementations=self.platform_implementations,
            store=(
                PositionStore(settings.positions_file)
                if settings.positions_file
                else None
            ),
            on_realized_pnl=self._on_realized_pnl,
            on_exit=self._on_exit_record,
        )
        self.positions.exit_on_source_sell = settings.smart_money_exit_on_source_sell
        # Order-flow exit: the trader decodes every trade, so it owns the tracker
        # and hands it to the position monitor. None leaves the exit off.
        self.flow_tracker = (
            FlowTracker(
                limits=FlowExitLimits(
                    min_hold_seconds=settings.flow_exit_min_hold_seconds,
                    max_large_sell_curve_pct=settings.flow_exit_max_large_sell_curve_pct,
                    min_buys=settings.flow_exit_min_buys,
                    exhaustion_net_flow_sol=settings.flow_exit_exhaustion_net_flow_sol,
                    exhaustion_min_mult=settings.flow_exit_exhaustion_min_mult,
                )
            )
            if settings.flow_exit
            else None
        )
        if self.flow_tracker is not None:
            self.positions.flow_tracker = self.flow_tracker
        # Record every buy before it confirms, so a crash mid-send leaves a
        # pending record the next start resolves instead of an unmanaged coin.
        self.buyer.on_sent = self.positions.hold_pending

        # TradeEvent IDL parser
        self.idl_parser = IDLParser("idl/pump_fun_idl.json")
        self.create_event_discriminator = self.idl_parser.get_event_discriminators()[
            "CreateEvent"
        ]

        # State
        self.first_buyer: dict[str, str] = {}  # mint -> first buyer wallet
        self.tracked_mints: set[str] = set()  # mints launched, awaiting first trade
        self.copied_mints: set[str] = set()  # mints we already bought
        self._launch_slots: dict[str, int] = {}
        self._creator_wallets: dict[str, set[str]] = {}
        self._first_trade_prices: dict[str, float] = {}
        self._open_position_count = 0  # concurrent open positions guard
        self._copy_tasks: set[asyncio.Task] = set()
        self._health_server: HealthServer | None = None
        self._warehouse: DataWarehouse | None = None
        # Cluster exposure tracking (SOL amounts)
        self._creator_exposure: dict[str, float] = {}
        self._wallet_cluster_exposure: dict[str, float] = {}
        self._metadata_cluster_exposure: dict[str, float] = {}
        self._mint_buy_amount: dict[str, float] = {}

        # Cost config
        self.buy_amount_sol = settings.buy_amount
        self.tp_pct = Decimal(str(settings.take_profit_percentage or DEFAULT_TP_PCT))
        self.sl_pct = Decimal(str(settings.stop_loss_percentage or DEFAULT_SL_PCT))
        self.hold_seconds = settings.max_hold_time or DEFAULT_HOLD_SECONDS

    @property
    def stopped_on_error(self) -> bool:
        """Whether the listener or a trading task ended on an error, not a stop."""
        return False

    async def start(self) -> None:
        """Start listening for pump.fun launches and first trades."""
        logger.info("Starting SmartMoneyCopyTrader for pump.fun")
        if self.settings.dry_run:
            logger.info("DRY RUN mode: simulating buys/sells, no transactions sent")
        logger.info(f"Max open positions: {self.max_open_positions}")
        logger.info(f"Min liquidity: {self.min_liquidity_sol} SOL")

        await self._fetch_followable_wallets()
        await self._warm_up()
        resumed = await self.positions.resume()
        if resumed:
            self._open_position_count = len(resumed)
            logger.info(
                f"Resumed {len(resumed)} position(s) from the positions file; "
                f"no new copy opens while {self._open_position_count} are held"
            )

        logger.info(f"Proven wallets: {len(self.proven_wallets)}")

        if self.settings.health_port:
            self._health_server = HealthServer(
                host="127.0.0.1",
                port=self.settings.health_port,
                status=self._status_dict,
            )
            await self._health_server.start()
            logger.info(
                f"Health check server listening on 127.0.0.1:{self.settings.health_port}"
            )

        # Data warehouse for ML features
        if self.settings.warehouse_path:
            self._warehouse = await init_warehouse(self.settings.warehouse_path)
            logger.info(f"Data warehouse started at {self.settings.warehouse_path}")

        refresh_task = asyncio.create_task(
            self._refresh_wallet_loop(), name="smart-money-wallet-refresh"
        )
        reputation_task = asyncio.create_task(
            self._reputation_loop(), name="smart-money-reputation"
        )
        balance_task = asyncio.create_task(
            self._balance_loop(), name="smart-money-balance"
        )
        try:
            while True:
                try:
                    async with websockets.connect(
                        self.settings.wss_endpoint,
                        max_size=WEBSOCKET_MAX_MESSAGE_BYTES,
                    ) as ws:
                        await self._subscribe(ws)
                        logger.info("Subscribed to pump.fun logs")

                        while True:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
                            except TimeoutError:
                                continue
                            await self._on_message(ws, raw)
                except websockets.WebSocketException as e:
                    logger.warning(f"WebSocket error: {e}; reconnecting in 5s")
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    raise
        finally:
            refresh_task.cancel()
            reputation_task.cancel()
            balance_task.cancel()
            if self._health_server is not None:
                await self._health_server.stop()
                self._health_server = None
            if self._warehouse is not None:
                await close_warehouse()
            await asyncio.gather(refresh_task, reputation_task, return_exceptions=True)
            # Cancel the exit monitors and let each task end before the process
            # closes the client; the coins stay in the wallet for the next run.
            await self.positions.stop()

    async def _fetch_followable_wallets(self) -> None:
        """Pull followable wallets from pumpdata.fun (free, no key) and merge."""
        logger.info("Fetching followable wallets from pumpdata.fun...")
        try:
            import aiohttp

            async with aiohttp.ClientSession() as session:
                async with session.get(
                    "https://pumpdata.fun/wallets/top?followable=1&limit=50",
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    if resp.status != 200:
                        return
                    data = await resp.json()
        except Exception as e:
            logger.warning(f"Could not fetch followable wallets: {e}")
            return
        items = (
            data
            if isinstance(data, list)
            else data.get("wallets", [])
            if isinstance(data, dict)
            else []
        )
        new_wallets: set[str] = set()
        for w in items:
            addr = w.get("address") if isinstance(w, dict) else w
            if isinstance(addr, str) and addr.strip():
                try:
                    new_wallets.add(str(Pubkey.from_string(addr.strip())))
                except (TypeError, ValueError):
                    continue
        if not new_wallets:
            return
        before = len(self._file_wallets)
        self._file_wallets |= new_wallets
        self._rebuild_proven_wallets()
        logger.info(
            f"Fetched {len(new_wallets)} followable wallets from pumpdata.fun "
            f"(file {before} -> {len(self._file_wallets)})"
        )
        if self.auto_update_file and self.wallets_file and new_wallets - set():
            try:
                path = Path(self.wallets_file)
                existing = path.read_text(encoding="utf-8") if path.exists() else ""
                present = {
                    ln.strip()
                    for ln in existing.splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                }
                to_append = [w for w in sorted(new_wallets) if w not in present]
                if to_append:
                    with path.open("a", encoding="utf-8") as f:
                        f.write("\n# pumpdata.fun followable wallets\n")
                        for w in to_append:
                            f.write(w + "\n")
            except Exception as e:
                logger.warning(f"Could not append followable wallets: {e}")

    async def _warm_up(self) -> None:
        """Resolve quote token program and read wallet balance."""
        try:
            health = await self.solana_client.get_health()
            logger.info(f"RPC health check passed: {health}")
        except Exception as e:
            logger.warning(f"RPC health check failed: {e}")
        if self.wallets_file:
            self._file_wallets = load_wallets_from_file(self.wallets_file)
        self._refresh_history_wallets()
        self._rebuild_proven_wallets()
        self._log_wallet_sources()
        try:
            await self.solana_client.get_account_info(WSOL_MINT)
        except ValueError:
            logger.info("WSOL mint not yet indexed; continuing")
        balance = await self.solana_client.get_sol_balance(self.wallet.pubkey)
        sol = lamports_to_sol(balance)
        if self._initial_balance_sol is None:
            self._initial_balance_sol = sol
        self.risk_engine.update_peak(sol)
        logger.info(f"Wallet balance: {sol:.6f} SOL")

    async def _balance_loop(self) -> None:
        """Log the wallet balance periodically so the dashboard updates live.

        Reads at "confirmed" every 30s; a failed read is skipped, not fatal.
        """
        while True:
            await asyncio.sleep(30.0)
            try:
                balance = await self.solana_client.get_sol_balance(self.wallet.pubkey)
            except Exception as e:  # noqa: BLE001 - a missed balance read is fine
                logger.debug(f"Balance read failed: {e}")
                continue
            sol = lamports_to_sol(balance)
            self.risk_engine.update_peak(sol)
            logger.info(f"Wallet balance: {sol:.6f} SOL")

    async def _refresh_wallet_loop(self) -> None:
        """Refresh API leaderboard and local wallet file while the bot runs."""
        while True:
            await asyncio.sleep(self.refresh_seconds)
            try:
                api_wallets = await asyncio.to_thread(
                    fetch_proven_wallets,
                    self.top,
                    self.min_score,
                )
            except Exception as e:
                logger.warning(f"Smart-money wallet refresh failed: {e}")
                continue
            if api_wallets:
                self._api_wallets = api_wallets
            else:
                logger.info("Smart-money API returned no recent wallets")
            if self.wallets_file:
                self._file_wallets = load_wallets_from_file(self.wallets_file)
            self._refresh_history_wallets()
            self._rebuild_proven_wallets()
            self._log_wallet_sources()
            self._persist_new_wallets()

    def _refresh_history_wallets(self) -> None:
        """Refresh wallets that pass an out-of-sample copy simulation."""
        if not self.history_file:
            return
        self._history_wallets = set()
        self._wallet_scores = {}
        self._wallet_train_stats = {}
        try:
            copy_model = CopyModel(
                size_sol=self.buy_amount_sol,
                fee=float(DEFAULT_FEE),
                tip_sol=float(DEFAULT_TIP),
                buy_slippage=self.settings.buy_slippage,
                sell_slippage=self.settings.sell_slippage,
                impact_per_sol=float(DEFAULT_IMPACT_PER_SOL),
                take_profit=float(self.tp_pct),
                stop_loss=float(self.sl_pct),
                hold_seconds=self.hold_seconds,
                network_fee_sol=0.000005,
                buy_priority_fee_sol=self._priority_fee_estimate(
                    "buy", int(float(self.tp_pct) * 10000)
                ),
                sell_priority_fee_sol=self._priority_fee_estimate("sell"),
            )
            discovery, scored = walk_forward_wallets(
                self.history_file,
                model=copy_model,
                max_age_seconds=HISTORY_MAX_AGE_SECONDS,
                max_entry_runup_pct=self.max_entry_runup_pct,
                min_train_trades=HISTORY_MIN_TRADES,
                min_train_score=self.min_score,
            )
        except (OSError, UnicodeError, ValueError) as e:
            logger.warning(f"Smart-money history source failed: {e}")
            return
        eligible = [score for score in scored if score.eligible]
        eligible = [score for score in eligible if score.train_score >= self.min_score]
        eligible = eligible[: self.top]
        self._history_wallets = {score.wallet for score in eligible}
        self._wallet_scores = {score.wallet: score.train_score for score in eligible}
        self._wallet_train_stats = {
            score.wallet: (score.train_win_rate / 100.0, score.train_trades)
            for score in eligible
        }
        logger.info(
            "Smart-money history: "
            f"{discovery.accepted_events} recent trades, "
            f"{discovery.rejected_rows} skipped rows, "
            f"{discovery.skipped_bundle_buys} bundle-like buys and "
            f"{discovery.skipped_late_entries} late buys filtered, "
            f"{len(scored)} wallets scored, {len(eligible)} passed train and "
            "out-of-sample filters"
        )
        if eligible:
            top5 = ", ".join(
                f"{score.wallet[:8]}...={score.test_net_without_best_sol:+.4f} SOL"
                for score in eligible[:5]
            )
            logger.info(f"Top scored wallets: {top5}")
        if not self._history_wallets:
            logger.warning(
                "Smart-money history found no wallets meeting the training and "
                "out-of-sample trade and profitability rules; all new buys are gated"
            )

    def _rebuild_proven_wallets(self) -> None:
        sources = (
            self._api_wallets
            | self._file_wallets
            | self._history_wallets
            | self.learned_wallets
        )
        self.proven_wallets = (
            sources & self._history_wallets if self.history_file else sources
        )

    def _log_wallet_sources(self) -> None:
        logger.info(
            f"Smart-money wallet sources: API={len(self._api_wallets)}, "
            f"file={len(self._file_wallets)}, history={len(self._history_wallets)}, "
            f"active={len(self.proven_wallets)}"
        )

    def _wallets_to_append(self, existing_text: str) -> list[str]:
        """Canonical proven wallets not already present in the wallets file text."""
        present: set[str] = set()
        for line in existing_text.splitlines():
            candidate = line.strip()
            if not candidate or candidate.startswith("#"):
                continue
            try:
                present.add(str(Pubkey.from_string(candidate)))
            except (TypeError, ValueError):
                continue
        new: list[str] = []
        seen: set[str] = set()
        for wallet in sorted(self.proven_wallets):
            if wallet in present or wallet in seen:
                continue
            try:
                canonical = str(Pubkey.from_string(wallet))
            except (TypeError, ValueError):
                continue
            seen.add(canonical)
            new.append(canonical)
        return new

    def _persist_new_wallets(self) -> None:
        """Append newly proven wallets to the wallets file, preserving curated lines.

        Append-only and atomic: existing comments and curated entries are never
        rewritten or removed. Wallets already present (by canonical base58) are
        skipped, so each new wallet is written once. No-op when auto_update_file
        is off or no wallets file is configured.
        """
        if not self.auto_update_file or not self.wallets_file:
            return
        path = Path(self.wallets_file)
        try:
            existing_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            existing_text = ""
        valid_new = self._wallets_to_append(existing_text)
        if not valid_new:
            return
        header = (
            f"\n# ===== AUTO-UPDATED by bot @ "
            f"{datetime.now().isoformat(timespec='seconds')} =====\n"
            f"# {len(valid_new)} new proven wallets (API/history/learned); "
            f"curated entries above preserved.\n"
        )
        block = header + "\n".join(valid_new) + "\n"
        if existing_text and not existing_text.endswith("\n"):
            existing_text += "\n"
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            tmp.write_text(existing_text + block, encoding="utf-8")
            tmp.replace(path)
        except OSError as e:
            logger.warning(
                f"Could not auto-update wallets file {self.wallets_file}: {e}"
            )
            return
        logger.info(
            f"Auto-updated {self.wallets_file} with {len(valid_new)} new proven wallets"
        )

    def _wallet_on_cooldown(self, wallet: str) -> bool:
        """True if `wallet` was copied within the cooldown window."""
        if self.cooldown_seconds <= 0:
            return False
        last = self._last_copy_by_wallet.get(wallet)
        if last is None:
            return False
        return time.time() - last < self.cooldown_seconds

    def _position_size_multiplier(self, wallet: str) -> float:
        """Scale buy amount by wallet score (1.0 at score 100, clamped)."""
        if not self.wallet_score_multiplier:
            return 1.0
        score = self._wallet_scores.get(wallet)
        if score is None:
            return 1.0
        multiplier = score / 100.0
        return max(SCORE_MIN_MULTIPLIER, min(SCORE_MAX_MULTIPLIER, multiplier))

    def _daily_loss_hit(self) -> bool:
        """True if persisted UTC-day realized PnL hit the loss limit."""
        if self.max_daily_loss_sol is None:
            return False
        return self.risk_engine.daily_realized_sol <= -abs(self.max_daily_loss_sol)

    def _priority_fee_estimate(self, side: str, edge_bps: int = 0) -> float:
        """Estimate the configured priority fee for one transaction in SOL."""
        settings = self.settings
        cap = max(int(settings.hard_cap_prior_fee), 0)
        if settings.enable_dynamic_priority_fee:
            micro_lamports = cap
        elif settings.enable_fixed_priority_fee:
            micro_lamports = max(int(settings.fixed_priority_fee), 0)
        else:
            return 0.0
        if side == "buy" and edge_bps > 0:
            multiplier = min(1.0 + edge_bps / 500.0, 5.0)
            micro_lamports = int(micro_lamports * multiplier)
        micro_lamports = min(micro_lamports, cap)
        units = (settings.compute_units or {}).get(side, 200_000)
        return micro_lamports * int(units) / 1_000_000_000_000_000

    def _status_dict(self) -> dict:
        """JSON-serialisable snapshot of bot state for the /status endpoint."""
        return {
            "strategy": "smart_money_copy",
            "platform": self.platform.value,
            "proven_wallets": len(self.proven_wallets),
            "copied_mints": len(self.copied_mints),
            "tracked_mints": len(self.tracked_mints),
            "open_positions": self._open_position_count,
            "max_open_positions": self.max_open_positions,
            "min_liquidity_sol": self.min_liquidity_sol,
            "max_balance_usage_pct": self.max_balance_usage_pct,
            "max_daily_loss_sol": self.max_daily_loss_sol,
            "daily_realized_pnl": self.risk_engine.daily_realized_sol,
            "max_drawdown_sol": self.risk_engine.max_drawdown_sol,
            "position_size_equity_pct": self.risk_engine.position_size_equity_pct,
            "max_price_impact_pct": self.max_price_impact_pct,
            "session_realized_pnl": self._session_realized_pnl,
            "peak_equity_sol": self.risk_engine.peak_equity_sol,
            "unrealized_pnl_sol": self.positions.unrealized_pnl_sol(),
            "open_exposure_sol": self.positions.open_exposure_sol(),
            "account_nav_sol": self.risk_engine.account_nav(
                getattr(self, "_last_equity_sol", None) or 0.0,
                self.positions.unrealized_pnl_sol(),
            ),
            "max_unrealized_loss_sol": self.risk_engine.max_unrealized_loss_sol,
            "max_portfolio_heat_sol": self.risk_engine.max_portfolio_heat_sol,
            "tp_pct": float(self.tp_pct),
            "sl_pct": float(self.sl_pct),
            "hold_seconds": self.hold_seconds,
            "auto_discover": self.auto_discover,
            "auto_update_file": self.auto_update_file,
            "learned_wallets": len(self.learned_wallets),
            "kelly_sizing": self.kelly_sizing,
            "kelly_fraction": self.kelly_fraction,
            "creator_exposure_sol": sum(self._creator_exposure.values()),
            "wallet_cluster_exposure_sol": sum(self._wallet_cluster_exposure.values()),
            "metadata_cluster_exposure_sol": sum(
                self._metadata_cluster_exposure.values()
            ),
        }

    def _on_realized_pnl(self, pnl_sol: float) -> None:
        """Feed a closed position's realized SOL PnL to auto-discovery reputation."""
        self._session_realized_pnl = (
            getattr(self, "_session_realized_pnl", 0.0) + pnl_sol
        )
        self.risk_engine.add_realized(pnl_sol)
        self._open_position_count = max(0, self._open_position_count - 1)

        # Record Prometheus metrics
        if METRICS_AVAILABLE:
            METRICS_PNL_SOL.labels(result="win" if pnl_sol > 0 else "loss").inc(
                abs(pnl_sol)
            )
            METRICS_OPEN_POSITIONS.set(self._open_position_count)
            METRICS_SESSION_PNL_SOL.set(self._session_realized_pnl)

        # A closed position's mint is no longer watched; drop its routing state
        # so the maps stay proportional to open positions, not to history.
        for mint in [
            mint
            for mint in self._source_wallets
            if not self.positions.price_feed.is_watched(mint)
        ]:
            self._source_wallets.pop(mint, None)
            self._signal_times.pop(mint, None)
        if (
            self.max_daily_loss_sol is not None
            and self.risk_engine.daily_realized_sol <= -abs(self.max_daily_loss_sol)
        ):
            logger.warning(
                f"Daily loss limit {self.max_daily_loss_sol} SOL reached "
                f"(UTC-day PnL {self.risk_engine.daily_realized_sol:.6f} SOL); "
                f"no new copies will be opened"
            )

    def _on_exit_record(self, exit_data: dict) -> None:
        """Record exit data to warehouse and update cluster exposures."""
        if self._warehouse:
            self._warehouse.record_exit(**exit_data)

        self._release_copy_exposure(str(exit_data.get("mint", "")))

    def _release_copy_exposure(self, mint: str) -> None:
        """Release reserved exposure after a copy fails or its position exits."""
        buy_amount_sol = self._mint_buy_amount.pop(mint, 0.0)
        if buy_amount_sol <= 0:
            return

        creator_wallets = self._creator_wallets.get(mint, set())
        creator_key = next(iter(creator_wallets)) if creator_wallets else "unknown"
        self._creator_exposure[creator_key] = max(
            0.0, self._creator_exposure.get(creator_key, 0.0) - buy_amount_sol
        )
        self._wallet_cluster_exposure["default"] = max(
            0.0,
            self._wallet_cluster_exposure.get("default", 0.0) - buy_amount_sol,
        )
        self._metadata_cluster_exposure["default"] = max(
            0.0,
            self._metadata_cluster_exposure.get("default", 0.0) - buy_amount_sol,
        )

    async def _reputation_loop(self) -> None:
        """Auto-discover wallets that reach TP in the session."""
        if not self.auto_discover:
            return
        while True:
            await asyncio.sleep(30.0)
            now = time.time()
            for mint, candidate in list(self._forward_candidates.items()):
                if now - float(candidate["started"]) < self.hold_seconds:
                    continue
                user = str(candidate["user"])
                entry_price = float(candidate["entry_price"])
                peak_price = float(candidate["peak_price"])
                stats = self._reputation.setdefault(
                    user, {"judged": 0, "wins": 0, "duds": 0}
                )
                won = peak_price >= entry_price * (1.0 + float(self.tp_pct))
                stats["judged"] += 1
                stats["wins" if won else "duds"] += 1
                del self._forward_candidates[mint]

                judged = stats["judged"]
                win_rate = stats["wins"] / judged if judged else 0.0
                if judged >= 12 and win_rate >= 0.60:
                    if user not in self.learned_wallets:
                        self.learned_wallets.add(user)
                        self.proven_wallets.add(user)
                        logger.info(
                            f"Auto-discovered smart wallet {user[:8]}... "
                            f"win_rate={win_rate:.1%} judged={judged}"
                        )
                        self._persist_new_wallets()

                judged = stats["judged"]
                win_rate = stats["wins"] / judged if judged else 0.0
                if judged >= 12 and win_rate >= 0.60:
                    if user not in self.learned_wallets:
                        self.learned_wallets.add(user)
                        self.proven_wallets.add(user)
                        logger.info(
                            f"Auto-discovered smart wallet {user[:8]}... "
                            f"win_rate={win_rate:.1%} judged={judged}"
                        )
                        self._persist_new_wallets()

    async def _subscribe(self, ws) -> None:
        sub = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "logsSubscribe",
                "params": [
                    {"mentions": [str(PUMP_FUN_PROGRAM)]},
                    {"commitment": "processed"},
                ],
            }
        )
        await ws.send(sub)

    async def _on_message(self, ws, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if data.get("method") != "logsNotification":
            return
        value = data["params"]["result"]["value"]
        if value.get("err") is not None:
            return
        logs = value.get("logs", [])
        signature = value.get("signature", "unknown")
        context = data["params"]["result"].get("context") or {}
        slot = context.get("slot")

        # Try CreateEvent first (new token launch)
        token_info = self._parse_create_event(logs, signature, slot)
        if token_info:
            self._on_new_token(token_info)
            return

        # Try TradeEvent (buy/sell on a tracked token)
        self._parse_trade_events(logs, signature, slot)

    def _parse_create_event(
        self, logs: list[str], signature: str, slot: int | None
    ) -> TokenInfo | None:
        from_program = self._emitted_by_program(logs)
        for i, log in enumerate(logs):
            if "Program data:" not in log:
                continue
            if from_program is not None and not from_program[i]:
                continue
            try:
                encoded = log.split("Program data: ", 1)[1].strip()
                decoded = base64.b64decode(encoded)
            except (ValueError, TypeError):
                continue
            if len(decoded) < 8:
                continue
            if decoded[:8] != self.create_event_discriminator:
                continue
            decoded_event = self.idl_parser.decode_event_data(decoded, "CreateEvent")
            if not decoded_event:
                continue
            fields = decoded_event.get("fields", {})
            mint = fields.get("mint")
            if not mint:
                continue
            try:
                mint_pub = Pubkey.from_string(mint) if isinstance(mint, str) else mint
            except (TypeError, ValueError):
                continue
            return TokenInfo(
                name=str(fields.get("name", "")),
                symbol=str(fields.get("symbol", "")),
                uri=str(fields.get("uri", "")),
                mint=mint_pub,
                platform=Platform.PUMP_FUN,
                bonding_curve=(
                    Pubkey.from_string(fields["bonding_curve"])
                    if isinstance(fields.get("bonding_curve"), str)
                    else fields.get("bonding_curve")
                ),
                user=(
                    Pubkey.from_string(fields["user"])
                    if isinstance(fields.get("user"), str)
                    else fields.get("user")
                ),
                creator=(
                    Pubkey.from_string(fields["creator"])
                    if isinstance(fields.get("creator"), str)
                    else fields.get("creator")
                ),
                token_program_id=SystemAddresses.TOKEN_2022_PROGRAM,
                quote_mint=(
                    Pubkey.from_string(fields["quote_mint"])
                    if isinstance(fields.get("quote_mint"), str)
                    else fields.get("quote_mint")
                ),
                state_from_event=True,
                creation_timestamp=time.time(),
                creation_slot=slot,
            )
        return None

    def _parse_trade_events(
        self, logs: list[str], signature: str, slot: int | None
    ) -> None:
        from_program = self._emitted_by_program(logs)
        for i, log in enumerate(logs):
            if "Program data:" not in log:
                continue
            if from_program is not None and not from_program[i]:
                continue
            try:
                encoded = log.split("Program data: ", 1)[1].strip()
                decoded = base64.b64decode(encoded)
            except (ValueError, TypeError):
                continue
            if len(decoded) < 8:
                continue
            if decoded[:8] != TRADE_EVENT_DISCRIMINATOR:
                continue
            decoded_event = self.idl_parser.decode_event_data(decoded, "TradeEvent")
            if not decoded_event:
                continue
            fields = decoded_event.get("fields", {})
            mint = fields.get("mint")
            if not mint:
                continue
            mint_str = str(mint) if isinstance(mint, str) else str(mint)
            is_buy = fields.get("is_buy")
            if is_buy is None:
                continue
            user = fields.get("user")
            if not user:
                continue
            user_str = str(user) if isinstance(user, str) else str(user)

            trade_price = _trade_event_price(fields)
            if trade_price is None:
                continue
            reference_price = self._first_trade_prices.setdefault(mint_str, trade_price)

            # Record trade for data warehouse
            if self._warehouse:
                try:
                    quote_amount = int(
                        fields.get("quote_amount", fields.get("sol_amount", 0))
                    )
                    token_amount = int(fields.get("token_amount", 0))
                    sol_amount = quote_amount / 1_000_000_000
                    token_amount_adj = token_amount / (10**6)
                    self._warehouse.record_trade(
                        mint_str,
                        user_str,
                        is_buy,
                        sol_amount,
                        token_amount_adj,
                        trade_price,
                        signature,
                        slot or 0,
                    )
                except Exception:
                    pass

            candidate = self._forward_candidates.get(mint_str)
            if candidate is not None:
                candidate["peak_price"] = max(
                    float(candidate["peak_price"]), trade_price
                )

            # Feed the order-flow tracker before the position manager, so a dump
            # is visible to the exit loop on the same trade that moved the price.
            if self.flow_tracker is not None:
                try:
                    quote_amount = int(
                        fields.get("quote_amount", fields.get("sol_amount", 0))
                    )
                    curve_sol = (
                        float(fields.get("real_sol_reserves", 0)) / 1_000_000_000
                    )
                except (TypeError, ValueError):
                    quote_amount, curve_sol = 0, 0.0
                self.flow_tracker.record(
                    mint_str,
                    is_buy=bool(is_buy),
                    sol_amount=quote_amount / 1_000_000_000,
                    user=user_str,
                    curve_sol=curve_sol,
                )

            # Feed every decoded trade to the position manager: an open copy is
            # re-priced on the trade that moved it, not on the next poll.
            self.positions.note_trade(mint_str, trade_price)
            source_wallet = self._source_wallets.get(mint_str)
            if (
                not is_buy
                and source_wallet is not None
                and user_str == source_wallet
                and self.positions.note_source_sell(mint_str, trade_price)
            ):
                logger.info(
                    f"The copied wallet {source_wallet[:8]}... sold "
                    f"{mint_str[:8]}...; the copy exits with it"
                )

            if is_buy:
                if mint_str not in self.first_buyer:
                    self.first_buyer[mint_str] = user_str
                    logger.info(
                        f"First buy on {mint_str[:8]}... by {user_str[:8]}... "
                        f"proven={user_str in self.proven_wallets}"
                    )
                    launchers = self._creator_wallets.get(mint_str, set())
                    in_creation_slot = (
                        self._launch_slots.get(mint_str) is not None
                        and slot == self._launch_slots[mint_str]
                    )
                    if (
                        self.auto_discover
                        and user_str not in launchers
                        and not in_creation_slot
                    ):
                        self._forward_candidates[mint_str] = {
                            "user": user_str,
                            "entry_price": trade_price,
                            "peak_price": trade_price,
                            "started": time.time(),
                        }
                if should_copy_wallet_buy(
                    mint_str,
                    user_str,
                    is_buy=True,
                    proven_wallets=self.proven_wallets,
                    learned_wallets=(
                        self.learned_wallets & self._history_wallets
                        if self.history_file
                        else self.learned_wallets
                    ),
                    copied_mints=self.copied_mints,
                ):
                    block_reason = copy_signal_block_reason(
                        wallet=user_str,
                        creator_wallets=self._creator_wallets.get(mint_str, set()),
                        launch_slot=self._launch_slots.get(mint_str),
                        signal_slot=slot,
                        reference_price=reference_price,
                        signal_price=trade_price,
                        max_entry_runup_pct=self.max_entry_runup_pct,
                    )
                    if block_reason:
                        logger.info(
                            f"Skipping smart-money signal on {mint_str[:8]}...: "
                            f"{block_reason}"
                        )
                        continue
                    if self._daily_loss_hit():
                        logger.warning(
                            f"Skipping smart-money signal on {mint_str[:8]}...: "
                            f"daily loss limit {self.max_daily_loss_sol} SOL reached"
                        )
                        continue
                    if self._wallet_on_cooldown(user_str):
                        logger.info(
                            f"Skipping smart-money signal on {mint_str[:8]}...: "
                            f"wallet {user_str[:8]}... on cooldown"
                        )
                        continue
                    if (
                        self.max_open_positions is not None
                        and self._open_position_count >= self.max_open_positions
                    ):
                        logger.info(
                            f"Skipping smart-money signal on {mint_str[:8]}...: "
                            f"max open positions ({self.max_open_positions}) reached"
                        )
                        continue
                    size_multiplier = self._position_size_multiplier(user_str)
                    self.tracked_mints.discard(mint_str)
                    self.copied_mints.add(mint_str)
                    self._source_wallets[mint_str] = user_str
                    self._signal_times[mint_str] = time.monotonic()
                    self._open_position_count += 1
                    self._last_copy_by_wallet[user_str] = time.time()
                    _copy_task = asyncio.create_task(
                        self._copy_buy(mint_str, size_multiplier)
                    )
                    self._copy_tasks.add(_copy_task)
                    _copy_task.add_done_callback(self._copy_tasks.discard)

    def _emitted_by_program(self, logs: list[str]) -> list[bool] | None:
        emitters = self._emitting_program(logs)
        if not any(emitters):
            return None
        program_id = str(PUMP_FUN_PROGRAM)
        return [emitter == program_id for emitter in emitters]

    @staticmethod
    def _emitting_program(logs: list[str]) -> list[str | None]:
        emitters: list[str | None] = []
        stack: list[str] = []
        for log in logs:
            parts = log.split(" ")
            is_frame = len(parts) >= 3 and parts[0] == "Program"
            if is_frame and parts[2].startswith("invoke"):
                stack.append(parts[1])
                emitters.append(None)
                continue
            if is_frame and parts[2] in ("success", "failed"):
                emitters.append(None)
                if stack:
                    stack.pop()
                continue
            emitters.append(stack[-1] if stack else None)
        return emitters

    def _on_new_token(self, token_info: TokenInfo) -> None:
        """A new token launched: start tracking it for first-buyer detection."""
        mint_str = str(token_info.mint)
        if token_info.creation_slot is not None:
            self._launch_slots[mint_str] = token_info.creation_slot
        self._creator_wallets[mint_str] = {
            str(wallet)
            for wallet in (token_info.creator, token_info.user)
            if wallet is not None
        }
        if (
            mint_str in self.tracked_mints
            or mint_str in self.first_buyer
            or mint_str in self.copied_mints
        ):
            return
        self.tracked_mints.add(mint_str)
        logger.info(
            f"New token {token_info.symbol} ({mint_str[:8]}...) "
            f"tracking for first buyer"
        )
        # Record launch for data warehouse
        if self._warehouse:
            self._warehouse.record_launch(token_info, "", 0)
        # Clean up old tracked mints to prevent unbounded growth
        if len(self.tracked_mints) > 10_000:
            self.tracked_mints = set(list(self.tracked_mints)[-5_000:])
            self.first_buyer = {
                m: b for m, b in self.first_buyer.items() if m in self.tracked_mints
            }
            self._launch_slots = {
                m: slot
                for m, slot in self._launch_slots.items()
                if m in self.tracked_mints
            }
            self._creator_wallets = {
                m: wallets
                for m, wallets in self._creator_wallets.items()
                if m in self.tracked_mints
            }
            self._first_trade_prices = {
                m: price
                for m, price in self._first_trade_prices.items()
                if m in self.tracked_mints
            }

    def _abandon_copy(self, mint_str: str) -> None:
        """Release the slot and per-mint state of a copy that did not open."""
        self._release_copy_exposure(mint_str)
        self.copied_mints.discard(mint_str)
        self._source_wallets.pop(mint_str, None)
        self._signal_times.pop(mint_str, None)
        self._open_position_count = max(0, self._open_position_count - 1)

    async def _copy_buy(self, mint_str: str, size_multiplier: float = 1.0) -> None:
        """Copy the proven wallet's first buy on this mint."""
        try:
            mint = Pubkey.from_string(mint_str)
        except (TypeError, ValueError):
            self._abandon_copy(mint_str)
            return

        # Scale the configured amount by wallet score before the risk caps.
        base_amount_sol = self.buy_amount_sol * size_multiplier

        # Build a minimal TokenInfo from what we know
        token_info = TokenInfo(
            name="",
            symbol="",
            uri="",
            mint=mint,
            platform=Platform.PUMP_FUN,
            token_program_id=SystemAddresses.TOKEN_2022_PROGRAM,
            state_from_event=False,
        )

        # A copy buy is built from the curve accounts, so the curve must be read
        # here (a listener normally supplies them). Retry briefly: a coin just
        # detected may not have its creator indexed yet.
        curve_read = False
        pool_state: dict = {}
        implementations = get_platform_implementations(
            Platform.PUMP_FUN, self.solana_client
        )
        curve = implementations.curve_market
        address_provider = implementations.address_provider
        budget = max(self.settings.curve_refresh_budget, 0.0)
        deadline = time.time() + budget
        while True:
            try:
                pool_state = await curve.get_market_state(token_info)
                curve_read = True
            except Exception as e:
                logger.warning(f"Could not read curve for {mint_str[:8]}...: {e}")
                break
            if pool_state.get("creator") or time.time() >= deadline:
                break
            await asyncio.sleep(0.2)

        if curve_read:
            # The buy instruction is built from these curve accounts.
            token_info.bonding_curve = curve.pool_address(token_info)
            if hasattr(address_provider, "derive_associated_bonding_curve"):
                token_info.associated_bonding_curve = (
                    address_provider.derive_associated_bonding_curve(
                        mint, token_info.bonding_curve
                    )
                )
            fresh_creator = pool_state.get("creator")
            if fresh_creator:
                token_info.creator = (
                    Pubkey.from_string(fresh_creator)
                    if isinstance(fresh_creator, str)
                    else fresh_creator
                )
            # Liquidity guard: skip if curve liquidity below the configured floor.
            if self.min_liquidity_sol > 0:
                real_quote = pool_state.get("real_quote_reserves", 0)
                quote_decimals = pool_state.get("quote_decimals", 9)
                liquidity_sol = real_quote / (10**quote_decimals)
                if liquidity_sol < self.min_liquidity_sol:
                    logger.info(
                        f"Skipping smart-money signal on {mint_str[:8]}...: "
                        f"liquidity {liquidity_sol:.4f} SOL < {self.min_liquidity_sol} SOL"
                    )
                    self._abandon_copy(mint_str)
                    return

        # Without a creator the buy cannot be built; skip instead of sending a
        # transaction that reverts and wastes the priority fee.
        if token_info.creator is None:
            reason = (
                "curve creator not readable yet" if curve_read else "curve unreadable"
            )
            logger.info(f"Skipping smart-money signal on {mint_str[:8]}...: {reason}")
            self._abandon_copy(mint_str)
            return

        # Risk gate: read equity, apply the kill switches, then cap the spend by
        # the deployable balance, the equity percentage and the curve impact.
        try:
            equity_lamports = await self.solana_client.get_sol_balance(
                self.wallet.pubkey
            )
        except Exception as e:  # noqa: BLE001 - no equity read, no buy
            logger.warning(
                f"Skipping smart-money signal on {mint_str[:8]}...: "
                f"could not read the wallet balance ({e})"
            )
            self._abandon_copy(mint_str)
            return
        equity_sol = lamports_to_sol(equity_lamports)
        block, base_amount_sol = pre_buy_gate(
            self.risk_engine,
            equity_sol=equity_sol,
            base_amount_sol=base_amount_sol,
            unrealized_sol=self.positions.unrealized_pnl_sol(),
            open_exposure_sol=self.positions.open_exposure_sol(),
        )
        if block is not None:
            logger.info(f"Skipping smart-money signal on {mint_str[:8]}...: {block}")
            self._abandon_copy(mint_str)
            return

        # Kelly sizing: override base_amount_sol if enabled
        if self.kelly_sizing:
            source_wallet = self._source_wallets.get(mint_str, "")
            train_stats = self._wallet_train_stats.get(source_wallet)
            if train_stats is None:
                logger.info(
                    f"Skipping smart-money signal on {mint_str[:8]}...: "
                    "Kelly sizing requires walk-forward wallet history"
                )
                self._abandon_copy(mint_str)
                return
            observed_win_rate, wallet_trades = train_stats
            kelly_size = kelly_position_size(
                equity_sol=equity_sol,
                wallet_score=observed_win_rate * 100.0,
                wallet_trades=wallet_trades,
                take_profit_pct=float(self.tp_pct),
                stop_loss_pct=float(self.sl_pct),
                trailing_stop_pct=float(self.settings.trailing_stop_percentage or 0),
                kelly_fraction=self.kelly_fraction,
                max_position_pct=self.kelly_max_position_pct,
            )
            if kelly_size <= 0:
                logger.info(
                    f"Skipping smart-money signal on {mint_str[:8]}...: "
                    "walk-forward results show no positive Kelly edge"
                )
                self._abandon_copy(mint_str)
                return
            base_amount_sol = min(base_amount_sol, kelly_size)
            logger.info(
                f"Kelly sizing on {mint_str[:8]}...: "
                f"train_win_rate={observed_win_rate:.1%} trades={wallet_trades} "
                f"kelly_size={kelly_size:.6f} SOL -> base={base_amount_sol:.6f} SOL"
            )

        quote_decimals = int(pool_state.get("quote_decimals", 9) or 9)
        pool_sol = float(pool_state.get("virtual_quote_reserves", 0)) / (
            10**quote_decimals
        )
        pool_tokens = float(pool_state.get("virtual_token_reserves", 0)) / (
            10**TOKEN_DECIMALS
        )
        plan = plan_copy_buy(
            equity_sol=equity_sol,
            initial_equity_sol=self._initial_balance_sol,
            base_amount_sol=base_amount_sol,
            max_balance_usage_pct=self.max_balance_usage_pct,
            min_wallet_balance=self.min_wallet_balance,
            min_amount_sol=self.min_size_sol,
            max_impact_pct=self.max_price_impact_pct,
            pool_sol=pool_sol if pool_sol > 0 else None,
            pool_tokens=pool_tokens if pool_tokens > 0 else None,
            fee_rate=float(DEFAULT_FEE),
        )
        if not plan.allowed:
            logger.info(
                f"Skipping smart-money signal on {mint_str[:8]}...: "
                f"{plan.block_reason} (equity {equity_sol:.6f} SOL, "
                f"floor {plan.floor_sol:.6f} SOL)"
            )
            self._abandon_copy(mint_str)
            return
        buy_amount_sol = plan.amount_sol

        # Cluster limit checks
        creator = self._creator_wallets.get(mint_str, set())
        creator_key = next(iter(creator)) if creator else "unknown"
        creator_exposure = self._creator_exposure.get(creator_key, 0.0)
        if creator and self.max_per_creator_pct > 0:
            creator_limit = equity_sol * self.max_per_creator_pct
            creator_remaining = creator_limit - creator_exposure
            buy_amount_sol = min(buy_amount_sol, max(creator_remaining, 0.0))
            if buy_amount_sol < self.min_size_sol:
                logger.info(
                    f"Skipping smart-money signal on {mint_str[:8]}...: "
                    f"creator exposure {creator_exposure:.4f} SOL leaves less than "
                    f"the minimum size under the {creator_limit:.4f} SOL limit"
                )
                self._abandon_copy(mint_str)
                return

        # Wallet and metadata cluster keys are not derived yet. Do not aggregate
        # unrelated signals into a synthetic cluster or enforce a misleading cap.
        wallet_cluster = "default"
        metadata_cluster = "default"
        wallet_cluster_exposure = self._wallet_cluster_exposure.get(wallet_cluster, 0.0)
        metadata_cluster_exposure = self._metadata_cluster_exposure.get(
            metadata_cluster, 0.0
        )

        # Update cluster exposures
        self._creator_exposure[creator_key] = creator_exposure + buy_amount_sol
        self._wallet_cluster_exposure[wallet_cluster] = (
            wallet_cluster_exposure + buy_amount_sol
        )
        self._metadata_cluster_exposure[metadata_cluster] = (
            metadata_cluster_exposure + buy_amount_sol
        )
        self._mint_buy_amount[mint_str] = buy_amount_sol

        logger.info(
            f"Copy sizing on {mint_str[:8]}...: equity={equity_sol:.6f} SOL "
            f"floor={plan.floor_sol:.6f} base={base_amount_sol:.6f} "
            f"impact={plan.impact_pct:.2%} -> spend={buy_amount_sol:.6f} SOL"
        )

        # RugCheck gate: refuse coins the RugCheck summary scores too risky.
        # Required: when the read fails or runs past its budget the coin is
        # skipped rather than bought unseen.
        if self._rugcheck is not None:
            try:
                reason = await self._rugcheck.check(
                    token_info, CheckContext(self.solana_client)
                )
            except CheckUnavailable:
                reason = "rugcheck unavailable"
            except Exception as e:  # noqa: BLE001 - a failed check skips the coin
                reason = f"rugcheck error: {e}"
            if reason is not None:
                logger.info(
                    f"Skipping smart-money signal on {mint_str[:8]}...: {reason}"
                )
                self._abandon_copy(mint_str)
                return

        if self.settings.dry_run:
            logger.info(
                f"DRY RUN: simulating successful buy on {mint_str[:8]}... "
                f"spending {buy_amount_sol:.6f} SOL (no transaction sent)"
            )
            buy_submitted_at = time.monotonic()
            buy_confirmed_at = buy_submitted_at
            buy_result = TradeResult(
                success=True,
                platform=self.platform,
                tx_signature="dry-run-simulated",
                amount=buy_amount_sol,
                price=0.0,
            )
        else:
            # Estimate edge for priority fee: TP target minus modeled impact
            tp_target_bps = int(float(self.tp_pct) * 10000)  # e.g., 7.0 -> 70000 bps
            impact_bps = int(plan.impact_pct * 10000)
            edge_bps = max(tp_target_bps - impact_bps, 0)

            buy_submitted_at = time.monotonic()
            buy_result: TradeResult = await self.buyer.execute(
                token_info, buy_amount_override=buy_amount_sol, edge_bps=edge_bps
            )
            buy_confirmed_at = time.monotonic()

        if not buy_result.success:
            logger.error(
                f"Copy buy failed on {mint_str[:8]}...: {buy_result.error_message}"
            )
            # Record failed buy metric
            if METRICS_AVAILABLE:
                METRICS_TRADES_TOTAL.labels(side="buy", result="failed").inc()
                METRICS_RISK_BLOCKED.labels(reason="buy_failed").inc()
            # A buy that may have landed (its confirmation was lost) keeps its
            # pending record and slot: the resolver holds or clears it, and a
            # later sale releases the slot. A reverted or unsent buy frees both.
            if self.positions.resolve_failed_buy(token_info, buy_result):
                return
            self._abandon_copy(mint_str)
            return

        # Latency metrics: signal -> submit -> confirm
        signal_at = self._signal_times.pop(mint_str, None)
        total_latency_ms = None
        submit_latency_ms = None
        confirm_latency_ms = None
        if signal_at is not None:
            total_latency_ms = (buy_confirmed_at - signal_at) * 1000.0
            submit_latency_ms = (buy_submitted_at - signal_at) * 1000.0
            confirm_latency_ms = (buy_confirmed_at - buy_submitted_at) * 1000.0

        # Slippage metrics: modeled impact vs actual deviation
        expected_price = pool_state.get("price_per_token")
        modeled_impact_pct = plan.impact_pct
        actual_deviation = None
        if (
            isinstance(expected_price, (int, float))
            and expected_price > 0
            and buy_result.price
        ):
            actual_deviation = buy_result.price / float(expected_price) - 1.0

        slippage_diff = None
        if actual_deviation is not None and modeled_impact_pct is not None:
            slippage_diff = actual_deviation - modeled_impact_pct

        logger.info(
            f"Copy buy succeeded on {mint_str[:8]}... "
            f"sig={buy_result.tx_signature} "
            f"latency_total={f'{total_latency_ms:.0f}ms' if total_latency_ms is not None else 'n/a'} "
            f"latency_submit={f'{submit_latency_ms:.0f}ms' if submit_latency_ms is not None else 'n/a'} "
            f"latency_confirm={f'{confirm_latency_ms:.0f}ms' if confirm_latency_ms is not None else 'n/a'} "
            f"fill={buy_result.price:.8f} "
            f"modeled_impact={f'{modeled_impact_pct:.2%}' if modeled_impact_pct is not None else 'n/a'} "
            f"actual_dev={f'{actual_deviation:+.2%}' if actual_deviation is not None else 'n/a'} "
            f"slippage_diff={f'{slippage_diff:+.2%}' if slippage_diff is not None else 'n/a'}"
        )

        # Record Prometheus metrics for successful buy
        if METRICS_AVAILABLE:
            METRICS_TRADES_TOTAL.labels(side="buy", result="success").inc()
            METRICS_OPEN_POSITIONS.set(self._open_position_count)
            if total_latency_ms is not None:
                METRICS_BUY_LATENCY_MS.observe(total_latency_ms)
            if slippage_diff is not None:
                METRICS_BUY_SLIPPAGE.observe(slippage_diff)
            # Update wallet score metric
            source_wallet = self._source_wallets.get(mint_str, "")
            wallet_score = self._wallet_scores.get(source_wallet, 0.0)
            METRICS_WALLET_SCORE.labels(wallet=source_wallet[:8]).set(wallet_score)
            # Update cluster exposure metrics
            METRICS_CLUSTER_EXPOSURE.labels(cluster_type="creator").set(
                sum(self._creator_exposure.values())
            )
            METRICS_CLUSTER_EXPOSURE.labels(cluster_type="wallet_cluster").set(
                sum(self._wallet_cluster_exposure.values())
            )
            METRICS_CLUSTER_EXPOSURE.labels(cluster_type="metadata_cluster").set(
                sum(self._metadata_cluster_exposure.values())
            )

        # Record copy decision for data warehouse
        if self._warehouse:
            source_wallet = self._source_wallets.get(mint_str, "")
            wallet_score = self._wallet_scores.get(source_wallet, 0.0)
            self._warehouse.record_copy_decision(
                mint=mint_str,
                source_wallet=source_wallet,
                source_wallet_score=wallet_score,
                entry_price=buy_result.price or 0.0,
                buy_amount_sol=buy_amount_sol,
                modeled_impact_pct=modeled_impact_pct or 0.0,
                tx_signature=buy_result.tx_signature,
                fill_price=buy_result.price or 0.0,
                latency_ms=total_latency_ms or 0.0,
                slippage_diff=slippage_diff or 0.0,
            )

        # Open position in PositionManager for TP/SL/hold-cap exit handling
        source_wallet = self._source_wallets.get(mint_str, "")
        self.positions.open(token_info, buy_result, source_wallet=source_wallet)


def create_smart_money_copy_trader(
    settings: TraderSettings,
    proven_wallets: set[str] | None = None,
    wallets_file: str | None = None,
    refresh_seconds: float = 300.0,
    top: int = 100,
    min_score: float = 70.0,
    auto_discover: bool = True,
    history_file: str | None = None,
    max_entry_runup_pct: float = DEFAULT_MAX_ENTRY_RUNUP_PCT,
    min_liquidity_sol: float = 0.0,
    max_open_positions: int | None = 1,
    cooldown_seconds: float = WALLET_COPY_COOLDOWN_SECONDS,
    max_daily_loss_sol: float | None = None,
    wallet_score_multiplier: bool = True,
    auto_update_file: bool = True,
) -> SmartMoneyCopyTrader:
    """Factory: build a SmartMoneyCopyTrader from settings + proven wallets."""
    if proven_wallets is None:
        proven_wallets = fetch_proven_wallets(limit=top, min_score=min_score)
    return SmartMoneyCopyTrader(
        settings,
        proven_wallets,
        wallets_file,
        refresh_seconds=refresh_seconds,
        top=top,
        min_score=min_score,
        auto_discover=auto_discover,
        history_file=history_file,
        max_entry_runup_pct=max_entry_runup_pct,
        min_liquidity_sol=min_liquidity_sol,
        max_open_positions=max_open_positions,
        cooldown_seconds=cooldown_seconds,
        max_daily_loss_sol=max_daily_loss_sol,
        wallet_score_multiplier=wallet_score_multiplier,
        auto_update_file=auto_update_file,
    )
