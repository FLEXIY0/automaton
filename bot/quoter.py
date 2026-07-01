"""Чистая математика котирования: mid, волатильность, инвентарь -> bid/ask.

Функции без состояния и без I/O — именно этот модуль покрыт тестами плотнее
всего, потому что ошибка здесь = прямой убыток.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    tick_size: float        # шаг цены
    qty_step: float         # шаг количества
    min_order_qty: float
    min_order_amt: float    # минимальный номинал ордера в quote-валюте


@dataclass(frozen=True)
class QuotePair:
    bid: float | None       # None = эту сторону не котируем
    ask: float | None
    bid_qty: float
    ask_qty: float


def round_to_step(value: float, step: float, up: bool) -> float:
    """Округление к сетке шага. Цена bid — вниз, ask — вверх (в свою пользу)."""
    if step <= 0:
        raise ValueError("step must be > 0")
    n = value / step
    k = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    # Через целые шаги, чтобы не плодить хвосты двоичной арифметики.
    decimals = max(0, -int(math.floor(math.log10(step) + 1e-9)))
    return round(k * step, decimals + 2)


def half_spread(min_half: float, sigma_ratio: float) -> float:
    """Полуспред котирования.

    Спокойный рынок (ratio<=1): котируем минимально прибыльный спред.
    Волатильность растёт — спред расширяется пропорционально. Это эшелон 1
    защиты: та самая обратная связь без ИИ.
    """
    return min_half * max(1.0, sigma_ratio)


def inventory_ratio(base_value_usdt: float, max_inventory_usdt: float) -> float:
    """Нормированный инвентарь в [-1, 1]. >0 — перегружены монетой."""
    if max_inventory_usdt <= 0:
        return 0.0
    return max(-1.0, min(1.0, base_value_usdt / max_inventory_usdt))


def compute_quotes(
    mid: float,
    best_bid: float,
    best_ask: float,
    spec: InstrumentSpec,
    min_half: float,
    sigma_ratio: float,
    inv_ratio: float,
    skew_coef: float,
    order_notional: float,
) -> QuotePair:
    """Расчёт пары котировок.

    Инвентарный перекос: центр котирования сдвигается против позиции
    (набрали монету -> центр ниже -> ask ближе к рынку, bid дальше).
    При |inv_ratio| >= 1 сторона, увеличивающая позицию, отключается.
    """
    if mid <= 0 or best_bid <= 0 or best_ask <= best_bid:
        return QuotePair(None, None, 0.0, 0.0)

    half = half_spread(min_half, sigma_ratio)
    center = mid * (1.0 - inv_ratio * skew_coef * half)

    raw_bid = center * (1.0 - half)
    raw_ask = center * (1.0 + half)

    tick = spec.tick_size
    bid = round_to_step(raw_bid, tick, up=False)
    ask = round_to_step(raw_ask, tick, up=True)

    # Остаёмся мейкером: никогда не пересекаем противоположную сторону книги.
    bid = min(bid, round_to_step(best_ask - tick, tick, up=False))
    ask = max(ask, round_to_step(best_bid + tick, tick, up=True))

    # Спред между нашими котировками обязан покрывать круг комиссий.
    if bid > 0 and (ask - bid) / mid < 2 * min_half - 1e-12:
        # Внутри текущего рынка нет прибыльного места — не котируем вовсе.
        return QuotePair(None, None, 0.0, 0.0)

    bid_qty = _qty_for(order_notional, bid, spec)
    ask_qty = _qty_for(order_notional, ask, spec)

    quote_bid = bid if inv_ratio < 1.0 else None    # инвентарь полон — не покупаем
    quote_ask = ask if inv_ratio > -1.0 else None   # монеты нет/шорт-кап — не продаём

    if quote_bid is not None and bid_qty <= 0:
        quote_bid = None
    if quote_ask is not None and ask_qty <= 0:
        quote_ask = None

    return QuotePair(quote_bid, quote_ask, bid_qty, ask_qty)


def _qty_for(notional: float, price: float, spec: InstrumentSpec) -> float:
    if price <= 0:
        return 0.0
    qty = round_to_step(notional / price, spec.qty_step, up=False)
    if qty < spec.min_order_qty or qty * price < spec.min_order_amt:
        return 0.0
    return qty


def needs_reprice(
    current_price: float | None,
    desired_price: float | None,
    tick_size: float,
    reprice_ticks: int,
    order_age_sec: float,
    min_lifetime_sec: float,
) -> bool:
    """Переставлять ли ордер.

    Двойной фильтр — защита order-to-trade ratio (см. Compliance):
    цена должна уйти на >= reprice_ticks тиков И ордер прожил минимум
    min_lifetime_sec. Исключение — сторону нужно снять совсем.
    """
    if current_price is None:
        return desired_price is not None
    if desired_price is None:
        return True
    if order_age_sec < min_lifetime_sec:
        return False
    return abs(desired_price - current_price) >= reprice_ticks * tick_size - 1e-12
