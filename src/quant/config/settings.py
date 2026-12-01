from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml


@dataclass
class VenueConfig:
    name: str
    enabled: bool = True
    rpc_endpoint: str = ""
    ws_endpoint: str = ""
    api_key: str = ""
    api_secret: str = ""
    passphrase: str = ""
    max_rps: int = 50
    timeout: float = 30.0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketDataConfig:
    venues: dict[str, VenueConfig] = field(default_factory=dict)
    symbols: list[str] = field(default_factory=list)
    orderbook_depth: int = 20
    trade_history_limit: int = 1000
    update_interval_ms: int = 100
    use_websocket: bool = True


@dataclass
class RiskConfig:
    max_portfolio_var_pct: Decimal = Decimal("5.0")
    max_position_pct: Decimal = Decimal("10.0")
    max_venue_exposure_pct: Decimal = Decimal("30.0")
    max_symbol_exposure_pct: Decimal = Decimal("15.0")
    max_leverage: Decimal = Decimal("1.0")
    stop_loss_pct: Decimal = Decimal("2.0")
    max_drawdown_pct: Decimal = Decimal("10.0")
    var_confidence: Decimal = Decimal("0.99")
    var_horizon_days: int = 1
    position_limit_per_symbol: int = 1
    order_size_limit_usd: Decimal = Decimal("10000")
    daily_loss_limit_usd: Decimal = Decimal("5000")


@dataclass
class ExecutionConfig:
    default_venue: str = "jupiter"
    smart_routing: bool = True
    twap_default_slices: int = 10
    twap_default_interval_sec: int = 30
    vwap_lookback_minutes: int = 15
    max_slippage_bps: int = 50
    min_order_size_usd: Decimal = Decimal("10")
    max_order_size_usd: Decimal = Decimal("50000")
    fee_buffer_bps: int = 10
    retry_attempts: int = 3
    retry_delay_ms: int = 500


@dataclass
class StrategyConfig:
    name: str
    enabled: bool = True
    symbols: list[str] = field(default_factory=list)
    venues: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    risk_budget_pct: Decimal = Decimal("100.0")
    max_positions: int = 5
    signal_threshold: Decimal = Decimal("0.0")


@dataclass
class BacktestConfig:
    start_date: str = ""
    end_date: str = ""
    initial_capital: Decimal = Decimal("100000")
    commission_bps: Decimal = Decimal("5.0")
    slippage_bps: Decimal = Decimal("10.0")
    funding_rate_mode: str = "historical"
    data_frequency: str = "1m"
    warmup_bars: int = 100


@dataclass
class QuantConfig:
    market_data: MarketDataConfig = field(default_factory=MarketDataConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    strategies: list[StrategyConfig] = field(default_factory=list)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)
    log_level: str = "INFO"
    data_dir: str = "./quant_data"
    state_dir: str = "./quant_state"

    @classmethod
    def from_yaml(cls, path: str | Path) -> QuantConfig:
        with open(path) as f:
            data = yaml.safe_load(f)
        return cls._from_dict(data)

    @classmethod
    def _from_dict(cls, data: dict[str, Any]) -> QuantConfig:
        market_data = MarketDataConfig(
            venues={
                k: VenueConfig(**v)
                for k, v in data.get("market_data", {}).get("venues", {}).items()
            },
            symbols=data.get("market_data", {}).get("symbols", []),
            orderbook_depth=data.get("market_data", {}).get("orderbook_depth", 20),
            trade_history_limit=data.get("market_data", {}).get(
                "trade_history_limit", 1000
            ),
            update_interval_ms=data.get("market_data", {}).get(
                "update_interval_ms", 100
            ),
            use_websocket=data.get("market_data", {}).get("use_websocket", True),
        )

        risk_data = data.get("risk", {})
        risk = RiskConfig(
            max_portfolio_var_pct=Decimal(
                str(risk_data.get("max_portfolio_var_pct", "5.0"))
            ),
            max_position_pct=Decimal(str(risk_data.get("max_position_pct", "10.0"))),
            max_venue_exposure_pct=Decimal(
                str(risk_data.get("max_venue_exposure_pct", "30.0"))
            ),
            max_symbol_exposure_pct=Decimal(
                str(risk_data.get("max_symbol_exposure_pct", "15.0"))
            ),
            max_leverage=Decimal(str(risk_data.get("max_leverage", "1.0"))),
            stop_loss_pct=Decimal(str(risk_data.get("stop_loss_pct", "2.0"))),
            max_drawdown_pct=Decimal(str(risk_data.get("max_drawdown_pct", "10.0"))),
            var_confidence=Decimal(str(risk_data.get("var_confidence", "0.99"))),
            var_horizon_days=risk_data.get("var_horizon_days", 1),
            position_limit_per_symbol=risk_data.get("position_limit_per_symbol", 1),
            order_size_limit_usd=Decimal(
                str(risk_data.get("order_size_limit_usd", "10000"))
            ),
            daily_loss_limit_usd=Decimal(
                str(risk_data.get("daily_loss_limit_usd", "5000"))
            ),
        )

        exec_data = data.get("execution", {})
        execution = ExecutionConfig(
            default_venue=exec_data.get("default_venue", "jupiter"),
            smart_routing=exec_data.get("smart_routing", True),
            twap_default_slices=exec_data.get("twap_default_slices", 10),
            twap_default_interval_sec=exec_data.get("twap_default_interval_sec", 30),
            vwap_lookback_minutes=exec_data.get("vwap_lookback_minutes", 15),
            max_slippage_bps=exec_data.get("max_slippage_bps", 50),
            min_order_size_usd=Decimal(str(exec_data.get("min_order_size_usd", "10"))),
            max_order_size_usd=Decimal(
                str(exec_data.get("max_order_size_usd", "50000"))
            ),
            fee_buffer_bps=exec_data.get("fee_buffer_bps", 10),
            retry_attempts=exec_data.get("retry_attempts", 3),
            retry_delay_ms=exec_data.get("retry_delay_ms", 500),
        )

        strategies = [
            StrategyConfig(
                name=s["name"],
                enabled=s.get("enabled", True),
                symbols=s.get("symbols", []),
                venues=s.get("venues", []),
                params=s.get("params", {}),
                risk_budget_pct=Decimal(str(s.get("risk_budget_pct", "100.0"))),
                max_positions=s.get("max_positions", 5),
                signal_threshold=Decimal(str(s.get("signal_threshold", "0.0"))),
            )
            for s in data.get("strategies", [])
        ]

        backtest_data = data.get("backtest", {})
        backtest = BacktestConfig(
            start_date=backtest_data.get("start_date", ""),
            end_date=backtest_data.get("end_date", ""),
            initial_capital=Decimal(
                str(backtest_data.get("initial_capital", "100000"))
            ),
            commission_bps=Decimal(str(backtest_data.get("commission_bps", "5.0"))),
            slippage_bps=Decimal(str(backtest_data.get("slippage_bps", "10.0"))),
            funding_rate_mode=backtest_data.get("funding_rate_mode", "historical"),
            data_frequency=backtest_data.get("data_frequency", "1m"),
            warmup_bars=backtest_data.get("warmup_bars", 100),
        )

        return cls(
            market_data=market_data,
            risk=risk,
            execution=execution,
            strategies=strategies,
            backtest=backtest,
            log_level=data.get("log_level", "INFO"),
            data_dir=data.get("data_dir", "./quant_data"),
            state_dir=data.get("state_dir", "./quant_state"),
        )

    def to_yaml(self, path: str | Path) -> None:
        data = {
            "market_data": {
                "venues": {k: v.__dict__ for k, v in self.market_data.venues.items()},
                "symbols": self.market_data.symbols,
                "orderbook_depth": self.market_data.orderbook_depth,
                "trade_history_limit": self.market_data.trade_history_limit,
                "update_interval_ms": self.market_data.update_interval_ms,
                "use_websocket": self.market_data.use_websocket,
            },
            "risk": {
                "max_portfolio_var_pct": str(self.risk.max_portfolio_var_pct),
                "max_position_pct": str(self.risk.max_position_pct),
                "max_venue_exposure_pct": str(self.risk.max_venue_exposure_pct),
                "max_symbol_exposure_pct": str(self.risk.max_symbol_exposure_pct),
                "max_leverage": str(self.risk.max_leverage),
                "stop_loss_pct": str(self.risk.stop_loss_pct),
                "max_drawdown_pct": str(self.risk.max_drawdown_pct),
                "var_confidence": str(self.risk.var_confidence),
                "var_horizon_days": self.risk.var_horizon_days,
                "position_limit_per_symbol": self.risk.position_limit_per_symbol,
                "order_size_limit_usd": str(self.risk.order_size_limit_usd),
                "daily_loss_limit_usd": str(self.risk.daily_loss_limit_usd),
            },
            "execution": {
                "default_venue": self.execution.default_venue,
                "smart_routing": self.execution.smart_routing,
                "twap_default_slices": self.execution.twap_default_slices,
                "twap_default_interval_sec": self.execution.twap_default_interval_sec,
                "vwap_lookback_minutes": self.execution.vwap_lookback_minutes,
                "max_slippage_bps": self.execution.max_slippage_bps,
                "min_order_size_usd": str(self.execution.min_order_size_usd),
                "max_order_size_usd": str(self.execution.max_order_size_usd),
                "fee_buffer_bps": self.execution.fee_buffer_bps,
                "retry_attempts": self.execution.retry_attempts,
                "retry_delay_ms": self.execution.retry_delay_ms,
            },
            "strategies": [
                {
                    "name": s.name,
                    "enabled": s.enabled,
                    "symbols": s.symbols,
                    "venues": s.venues,
                    "params": s.params,
                    "risk_budget_pct": str(s.risk_budget_pct),
                    "max_positions": s.max_positions,
                    "signal_threshold": str(s.signal_threshold),
                }
                for s in self.strategies
            ],
            "backtest": {
                "start_date": self.backtest.start_date,
                "end_date": self.backtest.end_date,
                "initial_capital": str(self.backtest.initial_capital),
                "commission_bps": str(self.backtest.commission_bps),
                "slippage_bps": str(self.backtest.slippage_bps),
                "funding_rate_mode": self.backtest.funding_rate_mode,
                "data_frequency": self.backtest.data_frequency,
                "warmup_bars": self.backtest.warmup_bars,
            },
            "log_level": self.log_level,
            "data_dir": self.data_dir,
            "state_dir": self.state_dir,
        }
        with open(path, "w") as f:
            yaml.dump(data, f, default_flow_style=False)


DEFAULT_CONFIG = QuantConfig(
    market_data=MarketDataConfig(
        venues={
            "jupiter": VenueConfig(
                name="jupiter",
                enabled=True,
                rpc_endpoint="https://api.jup.ag",
                max_rps=50,
            ),
            "orca": VenueConfig(
                name="orca",
                enabled=True,
                rpc_endpoint="https://api.mainnet.orca.so",
                max_rps=30,
            ),
            "raydium": VenueConfig(
                name="raydium",
                enabled=True,
                rpc_endpoint="https://api.raydium.io",
                max_rps=30,
            ),
            "phoenix": VenueConfig(
                name="phoenix",
                enabled=True,
                rpc_endpoint="https://phoenix.trade/api",
                max_rps=20,
            ),
            "drift": VenueConfig(
                name="drift",
                enabled=True,
                rpc_endpoint="https://dlob.drift.trade",
                max_rps=20,
            ),
        },
        symbols=["SOL/USDC", "BTC/USDC", "ETH/USDC", "JUP/USDC", "RAY/USDC"],
    ),
    strategies=[
        StrategyConfig(
            name="market_making",
            enabled=False,
            symbols=["SOL/USDC"],
            venues=["phoenix", "orca"],
            params={"spread_bps": 20, "order_size_usd": 1000, "max_orders": 5},
            risk_budget_pct=Decimal("30.0"),
        ),
        StrategyConfig(
            name="stat_arb",
            enabled=False,
            symbols=["SOL/USDC", "BTC/USDC", "ETH/USDC"],
            venues=["jupiter", "orca", "raydium"],
            params={"lookback": 20, "zscore_threshold": 2.0, "max_holding_hours": 24},
            risk_budget_pct=Decimal("40.0"),
        ),
        StrategyConfig(
            name="momentum",
            enabled=False,
            symbols=["SOL/USDC", "JUP/USDC", "RAY/USDC"],
            venues=["jupiter", "drift"],
            params={
                "lookback": 60,
                "momentum_threshold": 0.02,
                "trailing_stop_pct": 1.5,
            },
            risk_budget_pct=Decimal("30.0"),
        ),
    ],
)
