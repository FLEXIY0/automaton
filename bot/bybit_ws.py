"""Публичный WebSocket Bybit v5 (spot): стакан + лента сделок.

Поддерживает локальную копию топа книги (snapshot/delta) и переподключение
с экспоненциальной задержкой. Потеря соединения отдаётся наверх колбэком —
решение «снять котировки» принимает движок, а не транспорт.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import aiohttp

log = logging.getLogger("bybit_ws")


@dataclass
class OrderBook:
    bids: dict[float, float] = field(default_factory=dict)
    asks: dict[float, float] = field(default_factory=dict)
    last_update: float = 0.0

    def apply(self, msg_type: str, data: dict, now: float) -> None:
        if msg_type == "snapshot":
            self.bids.clear()
            self.asks.clear()
        for price_s, qty_s in data.get("b", []):
            self._set(self.bids, float(price_s), float(qty_s))
        for price_s, qty_s in data.get("a", []):
            self._set(self.asks, float(price_s), float(qty_s))
        self.last_update = now

    @staticmethod
    def _set(side: dict[float, float], price: float, qty: float) -> None:
        if qty == 0:
            side.pop(price, None)
        else:
            side[price] = qty

    @property
    def best_bid(self) -> float | None:
        return max(self.bids) if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return min(self.asks) if self.asks else None

    @property
    def mid(self) -> float | None:
        bb, ba = self.best_bid, self.best_ask
        if bb is None or ba is None or ba <= bb:
            return None
        return (bb + ba) / 2

    def age_sec(self, now: float) -> float:
        return now - self.last_update if self.last_update else float("inf")


class BybitPublicWS:
    def __init__(
        self,
        url: str,
        symbol: str,
        on_book: Callable[[OrderBook], None],
        on_trade: Callable[[float, float, str], None],
        on_disconnect: Callable[[], Awaitable[None]],
    ) -> None:
        self.url = url
        self.symbol = symbol
        self.book = OrderBook()
        self.on_book = on_book
        self.on_trade = on_trade
        self.on_disconnect = on_disconnect
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._session_loop()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # сеть умерла — сообщаем и переподключаемся
                log.warning("WS разрыв: %s", exc)
            if self._stop.is_set():
                break
            await self.on_disconnect()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _session_loop(self) -> None:
        topics = [f"orderbook.50.{self.symbol}", f"publicTrade.{self.symbol}"]
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(self.url, heartbeat=20) as ws:
                await ws.send_json({"op": "subscribe", "args": topics})
                log.info("WS подключен, подписка: %s", topics)
                async for msg in ws:
                    if self._stop.is_set():
                        return
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        break
                    self._handle(json.loads(msg.data))
                raise ConnectionError("WS поток завершился")

    def _handle(self, payload: dict) -> None:
        topic = payload.get("topic", "")
        now = time.monotonic()
        if topic.startswith("orderbook."):
            self.book.apply(payload.get("type", "delta"), payload.get("data", {}), now)
            self.on_book(self.book)
        elif topic.startswith("publicTrade."):
            for t in payload.get("data", []):
                # S — сторона тейкера (агрессора), p/v — цена и объём.
                self.on_trade(float(t["p"]), float(t["v"]), t["S"])
