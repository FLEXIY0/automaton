"""Бумажная биржа: симуляция maker-исполнений на живой ленте сделок Bybit.

Модель исполнения СОЗНАТЕЛЬНО консервативная: наш bid считается исполненным,
только если рыночная сделка прошла СТРОГО НИЖЕ его цены (для ask — строго
выше). Сделка ровно по нашей цене в реальности зависит от места в очереди —
мы её не засчитываем. Paper-результат занижает реальные исполнения, значит
если стратегия в плюсе на бумаге — на живом рынке шансы не хуже.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field


@dataclass
class PaperOrder:
    order_id: int
    side: str            # "Buy" | "Sell"
    price: float
    qty: float
    created_at: float
    filled_qty: float = 0.0

    @property
    def remaining(self) -> float:
        return self.qty - self.filled_qty


@dataclass
class Fill:
    order_id: int
    side: str
    price: float
    qty: float
    fee_usdt: float
    ts: float


@dataclass
class PaperStats:
    orders_placed: int = 0
    orders_cancelled: int = 0
    fills: int = 0

    @property
    def order_to_trade(self) -> float:
        """(выставлено+отменено)/исполнено — метрика, за которую банят ключи."""
        actions = self.orders_placed + self.orders_cancelled
        return actions / self.fills if self.fills else float(actions)


class PaperExchange:
    def __init__(self, maker_fee: float, clock=time.time) -> None:
        self.maker_fee = maker_fee
        self.clock = clock
        self.orders: dict[int, PaperOrder] = {}
        self.fills: list[Fill] = []
        self.stats = PaperStats()
        self._ids = itertools.count(1)
        # Портфель: cash в USDT и позиция в базовой монете.
        self.cash_usdt = 0.0
        self.base_qty = 0.0
        self.fees_paid = 0.0

    # --- ордер-менеджмент ---------------------------------------------------

    def place(self, side: str, price: float, qty: float) -> PaperOrder:
        if side not in ("Buy", "Sell"):
            raise ValueError(side)
        if price <= 0 or qty <= 0:
            raise ValueError("price/qty must be > 0")
        order = PaperOrder(next(self._ids), side, price, qty, self.clock())
        self.orders[order.order_id] = order
        self.stats.orders_placed += 1
        return order

    def cancel(self, order_id: int) -> bool:
        if self.orders.pop(order_id, None) is not None:
            self.stats.orders_cancelled += 1
            return True
        return False

    def cancel_all(self) -> int:
        n = len(self.orders)
        self.stats.orders_cancelled += n
        self.orders.clear()
        return n

    def open_order(self, side: str) -> PaperOrder | None:
        for o in self.orders.values():
            if o.side == side:
                return o
        return None

    # --- исполнение по публичной ленте ---------------------------------------

    def on_public_trade(self, price: float, qty: float, taker_side: str) -> list[Fill]:
        """Рыночная сделка из ленты Bybit. taker_side — сторона агрессора.

        Агрессор Sell пробивает цены вниз: исполняет наши bid'ы с ценой > price.
        Агрессор Buy — наши ask'и с ценой < price. Строгое неравенство — см.
        комментарий модуля.
        """
        new_fills: list[Fill] = []
        remaining = qty
        side_hit = "Buy" if taker_side == "Sell" else "Sell"

        candidates = [o for o in self.orders.values() if o.side == side_hit]
        # Худшие для агрессора цены исполняются первыми (price-priority).
        candidates.sort(key=lambda o: -o.price if side_hit == "Buy" else o.price)

        for order in candidates:
            if remaining <= 0:
                break
            crossed = (price < order.price) if side_hit == "Buy" else (price > order.price)
            if not crossed:
                continue
            fill_qty = min(remaining, order.remaining)
            remaining -= fill_qty
            order.filled_qty += fill_qty
            fee = fill_qty * order.price * self.maker_fee
            self.fees_paid += fee
            if order.side == "Buy":
                self.cash_usdt -= fill_qty * order.price + fee
                self.base_qty += fill_qty
            else:
                self.cash_usdt += fill_qty * order.price - fee
                self.base_qty -= fill_qty
            fill = Fill(order.order_id, order.side, order.price, fill_qty, fee, self.clock())
            self.fills.append(fill)
            new_fills.append(fill)
            self.stats.fills += 1
            if order.remaining <= 1e-12:
                del self.orders[order.order_id]
        return new_fills

    # --- учёт -----------------------------------------------------------------

    def equity_usdt(self, mid: float) -> float:
        """PnL стратегии: cash + переоценка позиции по mid. Старт = 0."""
        return self.cash_usdt + self.base_qty * mid

    def inventory_value_usdt(self, mid: float) -> float:
        return self.base_qty * mid
