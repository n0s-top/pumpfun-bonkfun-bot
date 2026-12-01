from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from quant.config.settings import DEFAULT_CONFIG, QuantConfig
from quant.core.engine import QuantEngine
from quant.core.events import EventBus, set_event_bus
from quant.execution.engine import ExecutionEngine
from quant.market_data.manager import MarketDataManager
from quant.portfolio.manager import PortfolioManager
from quant.risk.manager import RiskManager
from quant.strategy.base import StrategyManager
from quant.strategy.sniping import create_sniping_strategy


class QuantTradingApp:
    def __init__(self, config: QuantConfig | None = None):
        self.config = config or DEFAULT_CONFIG
        self.event_bus = EventBus()
        set_event_bus(self.event_bus)
        self.engine: QuantEngine | None = None
        self._setup_logging()

    def _setup_logging(self) -> None:
        logging.basicConfig(
            level=getattr(logging, self.config.log_level),
            format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            handlers=[
                logging.StreamHandler(sys.stdout),
                logging.FileHandler("quant_trading.log"),
            ],
        )
        from utils.logger import install_secret_redaction

        install_secret_redaction()

    async def initialize(self) -> None:
        self.engine = QuantEngine(self.config, self.event_bus)

        portfolio_manager = PortfolioManager(self.config, self.engine, self.event_bus)
        risk_manager = RiskManager(self.config, self.engine, self.event_bus)
        execution_engine = ExecutionEngine(self.config, self.engine, self.event_bus)
        market_data_manager = MarketDataManager(self.config, self.event_bus)
        strategy_manager = StrategyManager(self.config, self.engine, self.event_bus)

        self.engine.register_component(portfolio_manager)
        self.engine.register_component(risk_manager)
        self.engine.register_component(execution_engine)
        self.engine.register_component(market_data_manager)
        self.engine.register_component(strategy_manager)

        if self.config.strategies:
            for s in self.config.strategies:
                if s.name == "sniping":
                    sniping_config = create_sniping_strategy(s.params)
                    strategy_manager.register_strategy(
                        type("SnipingStrategy", (), {})()
                    )

        await self.engine.start()

    async def run(self) -> None:
        if not self.engine:
            await self.initialize()

        try:
            while self.engine.state.name == "RUNNING":
                await asyncio.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self.engine:
            await self.engine.stop()

    def get_portfolio_summary(self) -> Any:
        if self.engine:
            portfolio_mgr = self.engine.get_component("portfolio_manager")
            if portfolio_mgr:
                return portfolio_mgr.get_summary()
        return None

    def get_risk_metrics(self) -> Any:
        if self.engine:
            risk_mgr = self.engine.get_component("risk_manager")
            if risk_mgr:
                return risk_mgr.get_metrics()
        return None

    def submit_order(self, order: Any) -> str:
        if self.engine:
            return self.engine.submit_order(order)
        return ""


async def main(config_path: str | None = None) -> None:
    config = DEFAULT_CONFIG
    if config_path:
        config = QuantConfig.from_yaml(config_path)

    app = QuantTradingApp(config)
    await app.run()


if __name__ == "__main__":
    config_path = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(main(config_path))
