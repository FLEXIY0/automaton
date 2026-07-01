"""Оркестратор paper-режима: связывает WS-данные, котировщик, риск и учёт.

Цикл раз в quote_interval_sec:
  1) проверка свежести стакана и риск-уровня;
  2) расчёт желаемых котировок (quoter);
  3) перестановка ордеров только при необходимости (order-to-trade guard);
  4) учёт PnL, дневной стоп, периодическая сводка.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .bybit_ws import BybitPublicWS, OrderBook
from .config import Config
from .ewma import VolMonitor
from .paper_exchange import PaperExchange
from .quoter import InstrumentSpec, compute_quotes, inventory_ratio, needs_reprice
from .risk import RiskConfig, RiskEngine, RiskLevel
from .state import DailyState

log = logging.getLogger("engine")


class PaperEngine:
    def __init__(self, cfg: Config, symbol: str, spec: InstrumentSpec) -> None:
        self.cfg = cfg
        self.symbol = symbol
        self.spec = spec

        self.vol = VolMonitor(
            float(cfg["volatility"]["lambda_short"]),
            float(cfg["volatility"]["lambda_long"]),
        )
        self.risk = RiskEngine(RiskConfig(
            daily_stop_usdt=cfg.daily_stop_usdt,
            pause_sigma_ratio=float(cfg["volatility"]["pause_ratio"]),
            crash_move_pct=float(cfg["risk"]["crash_move_pct"]),
            crash_window_sec=float(cfg["risk"]["crash_window_sec"]),
            halt_move_pct=float(cfg["risk"]["halt_move_pct"]),
            pause_cooldown_sec=float(cfg["risk"]["pause_cooldown_sec"]),
            book_staleness_sec=float(cfg["risk"]["book_staleness_sec"]),
            max_consecutive_errors=int(cfg["risk"]["max_consecutive_errors"]),
        ))
        self.exchange = PaperExchange(maker_fee=cfg.maker_fee)
        self.state = DailyState(cfg["runtime"]["state_file"])

        self.ws = BybitPublicWS(
            url=cfg["exchange"]["ws_public_url"],
            symbol=symbol,
            on_book=self._on_book,
            on_trade=self._on_trade,
            on_disconnect=self._on_disconnect,
        )
        self._order_created: dict[str, float] = {}   # side -> monotonic ts
        self._pnl_at_day_start = 0.0
        self._stop = asyncio.Event()

    # --- колбэки данных -----------------------------------------------------

    def _on_book(self, book: OrderBook) -> None:
        mid = book.mid
        if mid is not None:
            self.vol.on_mid(mid)
            self.risk.on_mid(mid)

    def _on_trade(self, price: float, qty: float, taker_side: str) -> None:
        fills = self.exchange.on_public_trade(price, qty, taker_side)
        for f in fills:
            log.info("FILL %s %s %.10g x %.10g (fee %.4f USDT)",
                     self.symbol, f.side, f.price, f.qty, f.fee_usdt)

    async def _on_disconnect(self) -> None:
        # Связи нет — котировкам в стакане делать нечего (dead-man поведение).
        n = self.exchange.cancel_all()
        self._order_created.clear()
        if n:
            log.warning("WS разрыв: снято ордеров: %d", n)

    # --- основной цикл --------------------------------------------------------

    async def run(self) -> None:
        if self.state.halted:
            log.error("Kill-switch активен: %s. Сброс — вручную в %s",
                      self.state.halted, self.state.path)
            return
        log.info("Paper-режим: %s | депозит %.0f USDT | дневной стоп %.2f USDT",
                 self.symbol, self.cfg.deposit, self.cfg.daily_stop_usdt)
        ws_task = asyncio.create_task(self.ws.run())
        try:
            await self._quote_loop()
        finally:
            self.ws.stop()
            ws_task.cancel()
            self.exchange.cancel_all()
            self._report(final=True)

    def stop(self) -> None:
        self._stop.set()

    async def _quote_loop(self) -> None:
        interval = float(self.cfg["quoting"]["quote_interval_sec"])
        summary_every = float(self.cfg["runtime"]["summary_interval_sec"])
        last_summary = time.monotonic()

        while not self._stop.is_set():
            await asyncio.sleep(interval)
            now = time.monotonic()
            book = self.ws.book
            mid = book.mid

            level = self.risk.evaluate(
                sigma_ratio=self.vol.sigma_ratio,
                daily_pnl_usdt=self._daily_pnl(mid),
                book_age_sec=book.age_sec(now),
            )
            if level is RiskLevel.HALT:
                self.exchange.cancel_all()
                self.state.set_halted(self.risk.halt_reason or "unknown")
                log.error("HALT: %s — бот остановлен до ручного сброса.",
                          self.risk.halt_reason)
                return
            if level is RiskLevel.PAUSE or mid is None or not self.vol.warmed_up:
                if self.exchange.cancel_all():
                    self._order_created.clear()
                    log.warning("PAUSE (%s): котировки сняты",
                                getattr(self.risk, "last_pause_reason", "warmup"))
                if now - last_summary >= summary_every:
                    self._report()
                    last_summary = now
                continue

            self._requote(book, mid, now)

            if mid is not None:
                self.state.set_daily_pnl(self._daily_pnl(mid))
            if now - last_summary >= summary_every:
                self._report()
                last_summary = now

    def _requote(self, book: OrderBook, mid: float, now: float) -> None:
        inv = inventory_ratio(
            self.exchange.inventory_value_usdt(mid), self.cfg.max_inventory_usdt
        )
        quotes = compute_quotes(
            mid=mid,
            best_bid=book.best_bid or 0.0,
            best_ask=book.best_ask or 0.0,
            spec=self.spec,
            min_half=self.cfg.min_half_spread,
            sigma_ratio=self.vol.sigma_ratio,
            inv_ratio=inv,
            skew_coef=float(self.cfg["quoting"]["inventory_skew"]),
            order_notional=self.cfg.order_notional,
        )
        for side, price, qty in (
            ("Buy", quotes.bid, quotes.bid_qty),
            ("Sell", quotes.ask, quotes.ask_qty),
        ):
            current = self.exchange.open_order(side)
            age = now - self._order_created.get(side, now)
            if not needs_reprice(
                current.price if current else None,
                price,
                self.spec.tick_size,
                int(self.cfg["quoting"]["reprice_ticks"]),
                order_age_sec=age,
                min_lifetime_sec=float(self.cfg["quoting"]["min_order_lifetime_sec"]),
            ):
                continue
            if current is not None:
                self.exchange.cancel(current.order_id)
                self._order_created.pop(side, None)
            if price is not None and qty > 0:
                self.exchange.place(side, price, qty)
                self._order_created[side] = now

    # --- учёт и отчётность -----------------------------------------------------

    def _daily_pnl(self, mid: float | None) -> float:
        if mid is None:
            return self.state.daily_pnl
        return self.exchange.equity_usdt(mid) - self._pnl_at_day_start

    def _report(self, final: bool = False) -> None:
        mid = self.ws.book.mid
        eq = self.exchange.equity_usdt(mid) if mid else 0.0
        s = self.exchange.stats
        log.info(
            "%s %s | PnL %+.4f USDT | комиссии %.4f | инвентарь %.2f USDT | "
            "сделок %d | ордеров %d | O/T ratio %.1f | sigma_ratio %.2f | risk %s",
            "ИТОГ" if final else "сводка", self.symbol, eq, self.exchange.fees_paid,
            self.exchange.inventory_value_usdt(mid) if mid else 0.0,
            s.fills, s.orders_placed, s.order_to_trade,
            self.vol.sigma_ratio, self.risk.level.value,
        )
