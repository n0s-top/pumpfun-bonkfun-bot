"""Everything one trader is configured with, built by `bot_runner` from a bot YAML."""

from dataclasses import dataclass, field

from interfaces.core import Platform

# Default for trade.max_exit_sell_attempts. The seller's own max_retries covers
# submission only, so a revert is retried in the monitor loop, where the price is
# re-read first. Bounded so a token that keeps reverting cannot pin the bot.
DEFAULT_MAX_EXIT_SELL_ATTEMPTS = 3

#: What the bot buys: coins as they launch, on their curve, or coins whose curve
#: has just migrated, in their new AMM pool.
ENTRIES = ("new_launch", "migration")


def entry_error(entry: str, *, extreme_fast_mode: bool) -> str | None:
    """Why `trade.entry` cannot run as configured, or None when it can."""
    if entry not in ENTRIES:
        return f"trade.entry must be one of {list(ENTRIES)}, not {entry!r}"
    if entry == "migration" and extreme_fast_mode:
        return (
            "trade.extreme_fast_mode does not apply to trade.entry: migration. "
            "A migrated coin is bought in its AMM pool, sized from the pool's "
            "reserves, which extreme_fast_mode never reads. Set "
            "extreme_fast_mode: false."
        )
    return None


@dataclass(frozen=True)
class TraderSettings:
    """One bot's trading configuration.

    Amounts are in whole quote units, times in seconds, slippages and
    percentages as fractions (0.25 is 25%). The endpoints carry their API key
    and are left out of the repr, as are the key and the geyser token.
    """

    rpc_endpoint: str = field(repr=False)
    wss_endpoint: str = field(repr=False)
    private_key: str = field(repr=False)
    buy_amount: float
    buy_slippage: float
    sell_slippage: float

    platform: Platform | str = Platform.PUMP_FUN
    # "new_launch" buys coins as they launch; "migration" buys them in the pool
    # their curve migrates to.
    entry: str = "new_launch"
    # LaunchLab platform config addresses to listen on; None is all the
    # platform covers.
    platform_configs: list[str] | None = None

    # Trading strategy: "universal" (default, buys every accepted launch) or
    # "smart_money_copy" (copies proven wallets' first buys, exits on TP/SL/hold-cap).
    strategy: str = "universal"
    # File of extra proven wallet addresses (JSON list or one-per-line text),
    # merged with the three.ws API leaderboard.
    smart_money_wallets_file: str | None = None
    # Recent SOL-quoted Mako JSONL used to discover cost-adjusted copy winners.
    smart_money_history_file: str | None = None
    smart_money_refresh_seconds: float = 300.0
    smart_money_top: int = 100
    smart_money_min_score: float = 70.0
    smart_money_auto_discover: bool = True
    # Maximum rise from the first observed trade price before a copy signal is skipped.
    smart_money_max_entry_runup_pct: float = 0.5
    # Minimum SOL liquidity in the curve before copying a buy; 0 disables.
    smart_money_min_liquidity_sol: float = 0.0
    # Cooldown (seconds) before copying the same wallet again; 0 disables.
    smart_money_cooldown_seconds: float = 300.0
    # Scale buy amount by wallet score (1.0 at score 100, clamped [0.5, 1.5]).
    smart_money_wallet_score_multiplier: bool = True
    # Append newly proven wallets (API/history/learned) to smart_money_wallets_file
    # at runtime, preserving curated comment lines. False keeps the file static.
    smart_money_auto_update_file: bool = True
    # Largest modeled constant-product price impact one copy buy may take;
    # None disables the cap. 0.05 = 5%.
    smart_money_max_price_impact_pct: float | None = 0.05
    # Leave a copied position when the wallet it copied sells.
    smart_money_exit_on_source_sell: bool = True
    # Refuse a copy smaller than this after the balance and impact caps (SOL).
    smart_money_min_size_sol: float = 0.005
    # Kelly sizing: use fractional Kelly based on wallet score/history
    smart_money_kelly_sizing: bool = False
    smart_money_kelly_fraction: float = 0.25
    smart_money_kelly_max_position_pct: float = 0.10
    # Cluster limits
    smart_money_max_per_creator_pct: float = 0.15
    smart_money_max_per_wallet_cluster_pct: float = 0.20
    smart_money_max_per_metadata_cluster_pct: float = 0.10
    # RugCheck pre-buy gate: refuse coins the RugCheck summary scores too risky.
    # Off by default; the check adds one HTTP read between detection and buy.
    smart_money_rugcheck: bool = False
    # Max normalised (0-100) risk score; a coin above this is skipped.
    smart_money_rugcheck_max_score: float = 40.0
    # Seconds the RugCheck read may take before the coin is skipped (required).
    smart_money_rugcheck_timeout: float = 1.5

    listener_type: str = "logs"
    geyser_endpoint: str | None = field(default=None, repr=False)
    geyser_api_token: str | None = field(default=None, repr=False)
    geyser_auth_type: str = "x-token"

    extreme_fast_mode: bool = False
    extreme_fast_token_amount: int = 30
    curve_refresh_budget: float = 2.0
    trust_create_event: bool = True

    # Keys are mint addresses or the aliases "sol"/"usdc"; SOL always falls back
    # to buy_amount.
    quote_amounts: dict[str, float] | None = None
    # None takes every quote asset that has a buy amount.
    allowed_quote_mints: list[str] | None = None
    # None takes every coin; a LaunchLab reward coin's transfer fee is paid on
    # the buy and again on the sell.
    max_transfer_fee_bps: int | None = None

    exit_strategy: str = "time_based"
    take_profit_percentage: float | None = None
    stop_loss_percentage: float | None = None
    max_hold_time: int | None = None
    trailing_stop_percentage: float | None = None
    breakeven_after_percentage: float | None = None
    time_stop_seconds: int | None = None
    # RSI exit (opt-in; None disables). Exit when RSI(period) crosses a bound:
    # below rsi_exit_below (oversold dump) or above rsi_exit_above (overbought).
    rsi_period: int | None = None
    rsi_exit_below: float | None = None
    rsi_exit_above: float | None = None
    price_check_interval: int = 10
    max_exit_sell_attempts: int = DEFAULT_MAX_EXIT_SELL_ATTEMPTS
    # Positions whose exit runs at once; the bot takes no new coin while this
    # many are open. Positions under `manual` or `marry_mode` are not counted.
    # None: no limit (the balance cap is the only constraint).
    max_open_positions: int | None = 1
    # SOL the wallet must hold for the bot to buy; below it, open positions
    # still run to their exit. None: no floor.
    min_wallet_balance: float | None = None
    # Fraction of the wallet's initial SOL the bot may deploy (0.8 = 80%); new
    # buys stop once the balance falls below the rest. None: no cap.
    max_balance_usage_pct: float | None = None
    # Stop new buys once UTC-day realized losses hit this (SOL). None: off.
    max_daily_loss_sol: float | None = None
    # Stop new buys when SOL balance falls this far from its UTC-day high (SOL).
    max_drawdown_sol: float | None = None
    # Cap each buy to this fraction of wallet SOL equity (1.0 = all equity). None: off.
    position_size_equity_pct: float | None = None
    # Block new buys once open positions' unrealized (mark-to-market) PnL falls
    # this far below zero (SOL). None: off.
    max_unrealized_loss_sol: float | None = None
    # Cap total capital deployed across open positions (SOL). None: off.
    max_portfolio_heat_sol: float | None = None

    # Order-flow exit (opt-in; False disables). Dumps a position on a whale sell,
    # buying drying up, or net flow turning negative while not in meaningful
    # profit. Thresholds mirror `flow_exit.FlowExitLimits`.
    flow_exit: bool = False
    flow_exit_min_hold_seconds: float = 90.0
    flow_exit_max_large_sell_curve_pct: float = 10.0
    flow_exit_min_buys: int = 1
    flow_exit_exhaustion_net_flow_sol: float = -0.1
    flow_exit_exhaustion_min_mult: float = 1.1

    enable_dynamic_priority_fee: bool = False
    enable_fixed_priority_fee: bool = True
    fixed_priority_fee: int = 200_000
    extra_priority_fee: float = 0.0
    hard_cap_prior_fee: int = 200_000

    max_retries: int = 3
    wait_time_after_creation: int = 15
    wait_time_after_buy: int = 15
    wait_time_before_new_token: int = 15
    max_token_age: int | float = 0.001
    # What `max_token_age` counts from: "detection" (when the listener saw the
    # coin) or "chain" (the slot its create landed in).
    age_from: str = "detection"
    token_wait_timeout: int = 30

    cleanup_mode: str = "disabled"
    cleanup_force_close_with_burn: bool = False
    cleanup_with_priority_fee: bool = True
    # SOL below which a coin the bot gave up on is burned at session end;
    # None burns none.
    cleanup_burn_given_up_below: float | None = None

    match_string: str | None = None
    bro_address: str | None = None
    # `filters.checks` as written in the bot YAML; None runs none.
    checks: list[dict] | None = None
    marry_mode: bool = False
    yolo_mode: bool = False

    # "buy", "sell" and "account_data_size" overrides; empty uses the venue's.
    compute_units: dict | None = None
    max_rps: float = 25.0

    # Dry-run / paper trading: simulate buys and sells without sending
    # transactions. No funds move; every fill is assumed to succeed at the
    # observed price. For validation before risking real SOL.
    dry_run: bool = False

    # HTTP health check server. Port 0 (or None) disables it; otherwise the
    # server binds 0.0.0.0:<health_port> and serves /health and /status.
    health_port: int = 0

    # Where open positions are kept across restarts; None keeps them in memory
    # only. bot_runner sets `positions/<bot name>.json`.
    positions_file: str | None = None

    # Data warehouse for ML features; None disables. Path is directory root.
    warehouse_path: str | None = "data/warehouse"
