from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4

from quant.core.data import Order, OrderStatus, OrderType, Side, Venue
from quant.core.engine import Component
from quant.core.events import Event, EventType, get_event_bus


class ExecutionAlgorithm(Enum):
    MARKET = "market"
    LIMIT = "limit"
    TWAP = "twap"
    VWAP = "vwap"
    ICEBERG = "iceberg"
    SMART = "smart"


@dataclass
class ExecutionPlan:
    algorithm: ExecutionAlgorithm
    symbol: str
    venue: Venue | None
    side: Side
    total_size: Decimal
    limit_price: Decimal | None = None
    params: dict[str, Any] = field(default_factory=dict)
    slices: list[dict] = field(default_factory=list)


@dataclass
class ExecutionReport:
    plan: ExecutionPlan
    filled_size: Decimal = Decimal("0")
    avg_fill_price: Decimal = Decimal("0")
    total_fees: Decimal = Decimal("0")
    status: str = "pending"
    child_orders: list[str] = field(default_factory=list)
    start_time: float = field(default_factory=time.time)
    end_time: float | None = None


class ExecutionAlgorithmBase(ABC):
    def __init__(self, engine: Any, event_bus: Any = None):
        self.engine = engine
        self.event_bus = event_bus or get_event_bus()
        self._active_plans: dict[str, ExecutionReport] = {}

    @abstractmethod
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        pass

    @abstractmethod
    async def cancel(self, plan_id: str) -> None:
        pass

    def _create_child_order(
        self, plan: ExecutionPlan, size: Decimal, price: Decimal | None = None
    ) -> Order:
        order = Order(
            symbol=plan.symbol,
            venue=plan.venue,
            side=plan.side,
            order_type=OrderType.LIMIT if price else OrderType.MARKET,
            size=size,
            price=price,
            metadata={
                "plan_id": plan.params.get("plan_id", ""),
                "algo": plan.algorithm.value,
            },
        )
        return order


class MarketExecution(ExecutionAlgorithmBase):
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        report = ExecutionReport(plan=plan)
        self._active_plans[plan.params.get("plan_id", str(uuid4()))] = report

        order = self._create_child_order(plan, plan.total_size)
        order_id = self.engine.submit_order(order)
        report.child_orders.append(order_id)
        report.status = "submitted"

        return report

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class LimitExecution(ExecutionAlgorithmBase):
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        report = ExecutionReport(plan=plan)
        plan_id = plan.params.get("plan_id", str(uuid4()))
        self._active_plans[plan_id] = report

        order = self._create_child_order(plan, plan.total_size, plan.limit_price)
        order_id = self.engine.submit_order(order)
        report.child_orders.append(order_id)
        report.status = "submitted"

        return report

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class TWAPExecution(ExecutionAlgorithmBase):
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        report = ExecutionReport(plan=plan)
        plan_id = plan.params.get("plan_id", str(uuid4()))
        self._active_plans[plan_id] = report

        slices = plan.params.get("slices", 10)
        interval = plan.params.get("interval_sec", 30)
        slice_size = plan.total_size / slices

        for i in range(slices):
            if plan.limit_price:
                price_adj = Decimal(str(1 + (i * 0.0001)))
                price = (
                    plan.limit_price * price_adj
                    if plan.side == Side.BUY
                    else plan.limit_price / price_adj
                )
            else:
                price = None

            order = self._create_child_order(plan, slice_size, price)
            order.metadata["slice"] = i
            order.metadata["total_slices"] = slices
            order_id = self.engine.submit_order(order)
            report.child_orders.append(order_id)

            if i < slices - 1:
                await asyncio.sleep(interval)

        report.status = "submitted"
        return report

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class VWAPExecution(ExecutionAlgorithmBase):
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        report = ExecutionReport(plan=plan)
        plan_id = plan.params.get("plan_id", str(uuid4()))
        self._active_plans[plan_id] = report

        lookback_minutes = plan.params.get("lookback_minutes", 15)
        profile = await self._get_volume_profile(
            plan.symbol, plan.venue, lookback_minutes
        )

        if not profile:
            return await MarketExecution(self.engine).execute(plan)

        total_volume = sum(profile)
        slices = plan.params.get("slices", len(profile))

        for i, vol in enumerate(profile[:slices]):
            slice_size = plan.total_size * Decimal(str(vol / total_volume))
            if slice_size == 0:
                continue

            if plan.limit_price:
                price_adj = Decimal(str(1 + (i * 0.0001)))
                price = (
                    plan.limit_price * price_adj
                    if plan.side == Side.BUY
                    else plan.limit_price / price_adj
                )
            else:
                price = None

            order = self._create_child_order(plan, slice_size, price)
            order.metadata["slice"] = i
            order.metadata["vwap_weight"] = vol / total_volume
            order_id = self.engine.submit_order(order)
            report.child_orders.append(order_id)

            await asyncio.sleep(60)

        report.status = "submitted"
        return report

    async def _get_volume_profile(
        self, symbol: str, venue: Venue | None, minutes: int
    ) -> list[float] | None:
        return [1.0] * minutes

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class IcebergExecution(ExecutionAlgorithmBase):
    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        report = ExecutionReport(plan=plan)
        plan_id = plan.params.get("plan_id", str(uuid4()))
        self._active_plans[plan_id] = report

        visible_size = plan.params.get("visible_size", plan.total_size / 5)
        remaining = plan.total_size

        while remaining > 0:
            slice_size = min(visible_size, remaining)
            order = self._create_child_order(plan, slice_size, plan.limit_price)
            order.metadata["iceberg"] = True
            order_id = self.engine.submit_order(order)
            report.child_orders.append(order_id)

            remaining -= slice_size
            await asyncio.sleep(plan.params.get("interval_sec", 10))

        report.status = "submitted"
        return report

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class SmartOrderRouter(ExecutionAlgorithmBase):
    def __init__(self, engine: Any, event_bus: Any = None):
        super().__init__(engine, event_bus)
        self._venue_latency: dict[Venue, float] = {}
        self._venue_fees: dict[Venue, Decimal] = {}
        self._venue_liquidity: dict[Venue, Decimal] = {}

    async def execute(self, plan: ExecutionPlan) -> ExecutionReport:
        if plan.venue:
            return await MarketExecution(self.engine).execute(plan)

        best_venue = await self._find_best_venue(
            plan.symbol, plan.side, plan.total_size
        )
        if not best_venue:
            return ExecutionReport(plan=plan, status="failed")

        plan.venue = best_venue
        return await MarketExecution(self.engine).execute(plan)

    async def _find_best_venue(
        self, symbol: str, side: Side, size: Decimal
    ) -> Venue | None:
        venues = [Venue.JUPITER, Venue.ORCA, Venue.RAYDIUM_CLMM, Venue.PHOENIX]
        best_venue = None
        best_score = Decimal("-1")

        for venue in venues:
            score = await self._score_venue(venue, symbol, side, size)
            if score > best_score:
                best_score = score
                best_venue = venue

        return best_venue

    async def _score_venue(
        self, venue: Venue, symbol: str, side: Side, size: Decimal
    ) -> Decimal:
        latency_score = Decimal("1") / Decimal(str(self._venue_latency.get(venue, 1.0)))
        fee_score = Decimal("1") / (
            self._venue_fees.get(venue, Decimal("0.001")) + Decimal("0.0001")
        )
        liquidity_score = self._venue_liquidity.get(venue, Decimal("1"))

        return (
            latency_score * Decimal("0.3")
            + fee_score * Decimal("0.4")
            + liquidity_score * Decimal("0.3")
        )

    def update_venue_metrics(
        self, venue: Venue, latency: float, fee: Decimal, liquidity: Decimal
    ) -> None:
        self._venue_latency[venue] = latency
        self._venue_fees[venue] = fee
        self._venue_liquidity[venue] = liquidity

    async def cancel(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            for order_id in report.child_orders:
                self.engine.cancel_order(order_id)
            report.status = "cancelled"


class ExecutionEngine(Component):
    def __init__(self, config: Any, engine: Any, event_bus: Any = None):
        super().__init__("execution_engine", event_bus)
        self.config = config
        self.engine = engine
        self.execution_config = config.execution

        self._algorithms: dict[ExecutionAlgorithm, ExecutionAlgorithmBase] = {}
        self._smart_router = SmartOrderRouter(engine, event_bus)
        self._active_plans: dict[str, ExecutionReport] = {}

    async def start(self) -> None:
        self._algorithms = {
            ExecutionAlgorithm.MARKET: MarketExecution(self.engine, self.event_bus),
            ExecutionAlgorithm.LIMIT: LimitExecution(self.engine, self.event_bus),
            ExecutionAlgorithm.TWAP: TWAPExecution(self.engine, self.event_bus),
            ExecutionAlgorithm.VWAP: VWAPExecution(self.engine, self.event_bus),
            ExecutionAlgorithm.ICEBERG: IcebergExecution(self.engine, self.event_bus),
            ExecutionAlgorithm.SMART: self._smart_router,
        }

        self.event_bus.subscribe(EventType.FILL, self._on_fill)
        self.event_bus.subscribe(EventType.ORDER_UPDATE, self._on_order_update)

    async def stop(self) -> None:
        for plan_id in list(self._active_plans.keys()):
            await self.cancel_plan(plan_id)

    def execute_order(self, order: Order) -> str:
        plan = self._order_to_plan(order)
        plan_id = plan.params.get("plan_id", str(uuid4()))
        return self._submit_plan(plan_id, plan)

    def _order_to_plan(self, order: Order) -> ExecutionPlan:
        algo = ExecutionAlgorithm.MARKET
        if order.order_type == OrderType.LIMIT:
            algo = ExecutionAlgorithm.LIMIT
        elif order.order_type == OrderType.TWAP:
            algo = ExecutionAlgorithm.TWAP
        elif order.order_type == OrderType.VWAP:
            algo = ExecutionAlgorithm.VWAP
        elif order.order_type == OrderType.ICEBERG:
            algo = ExecutionAlgorithm.ICEBERG

        return ExecutionPlan(
            algorithm=algo,
            symbol=order.symbol,
            venue=order.venue,
            side=order.side,
            total_size=order.size,
            limit_price=order.price,
            params={
                "plan_id": order.client_order_id,
                "slices": order.metadata.get("twap_slices", 10),
                "interval_sec": order.metadata.get("twap_interval", 30),
                "lookback_minutes": order.metadata.get("vwap_lookback", 15),
                "visible_size": order.metadata.get("iceberg_visible", order.size / 5),
            },
        )

    def _submit_plan(self, plan_id: str, plan: ExecutionPlan) -> str:
        algo = self._algorithms.get(plan.algorithm)
        if not algo:
            plan_id = plan_id
            return plan_id

        asyncio.create_task(self._execute_plan(plan_id, plan, algo))
        return plan_id

    async def _execute_plan(
        self, plan_id: str, plan: ExecutionPlan, algo: ExecutionAlgorithmBase
    ) -> None:
        report = await algo.execute(plan)
        self._active_plans[plan_id] = report

    async def cancel_plan(self, plan_id: str) -> None:
        report = self._active_plans.get(plan_id)
        if report:
            algo = self._algorithms.get(report.plan.algorithm)
            if algo:
                await algo.cancel(plan_id)
            report.status = "cancelled"

    def get_plan_status(self, plan_id: str) -> ExecutionReport | None:
        return self._active_plans.get(plan_id)

    def _on_fill(self, event: Event) -> None:
        fill = event.payload
        for plan_id, report in self._active_plans.items():
            if fill.client_order_id in report.child_orders:
                report.filled_size += fill.size
                if report.filled_size > 0:
                    total_notional = (
                        report.avg_fill_price * (report.filled_size - fill.size)
                        + fill.price * fill.size
                    )
                    report.avg_fill_price = total_notional / report.filled_size
                report.total_fees += fill.fee

                if report.filled_size >= report.plan.total_size:
                    report.status = "filled"
                    report.end_time = time.time()

    def _on_order_update(self, event: Event) -> None:
        order = event.payload
        for plan_id, report in self._active_plans.items():
            if order.client_order_id in report.child_orders:
                if order.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED):
                    report.status = (
                        "failed"
                        if order.status == OrderStatus.REJECTED
                        else "cancelled"
                    )
                    report.end_time = time.time()
