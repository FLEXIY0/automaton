import pytest

from bot.quoter import (
    InstrumentSpec, compute_quotes, half_spread, inventory_ratio,
    needs_reprice, round_to_step,
)

SPEC = InstrumentSpec("TESTUSDT", tick_size=0.0001, qty_step=0.1,
                      min_order_qty=1.0, min_order_amt=1.0)
MIN_HALF = 0.0014  # (2*0.001 + 0.0008)/2


def quotes(mid=0.1, bb=0.0995, ba=0.1005, inv=0.0, sigma=1.0, **kw):
    return compute_quotes(mid, bb, ba, SPEC, MIN_HALF, sigma, inv,
                          skew_coef=0.6, order_notional=10.0, **kw)


def test_round_to_step_directions():
    assert round_to_step(0.10037, 0.0001, up=False) == pytest.approx(0.1003)
    assert round_to_step(0.10031, 0.0001, up=True) == pytest.approx(0.1004)
    # значение уже на сетке не двигается
    assert round_to_step(0.1003, 0.0001, up=True) == pytest.approx(0.1003)


def test_quotes_are_profitable_and_inside_book():
    q = quotes()
    assert q.bid is not None and q.ask is not None
    assert q.bid < 0.1 < q.ask
    # круг: спред покрывает 2 комиссии + edge
    assert (q.ask - q.bid) / 0.1 >= 2 * MIN_HALF - 1e-9
    # мейкер: не пересекаем книгу
    assert q.bid < 0.1005 and q.ask > 0.0995


def test_volatility_widens_spread():
    calm, storm = quotes(sigma=1.0), quotes(sigma=3.0)
    assert (storm.ask - storm.bid) > (calm.ask - calm.bid)
    assert half_spread(MIN_HALF, 3.0) == pytest.approx(MIN_HALF * 3)
    assert half_spread(MIN_HALF, 0.5) == pytest.approx(MIN_HALF)  # не сужаем ниже минимума


def test_inventory_skew_shifts_quotes_down_when_long():
    flat, long_ = quotes(inv=0.0), quotes(inv=0.8)
    # набрали монету -> обе котировки ниже: продаём охотнее, покупаем неохотнее
    assert long_.ask < flat.ask
    assert long_.bid < flat.bid


def test_full_inventory_disables_buy_side():
    q = quotes(inv=1.0)
    assert q.bid is None and q.ask is not None
    q = quotes(inv=-1.0)
    assert q.ask is None and q.bid is not None


def test_inventory_ratio_clamps():
    assert inventory_ratio(100.0, 45.0) == 1.0
    assert inventory_ratio(-100.0, 45.0) == -1.0
    assert inventory_ratio(22.5, 45.0) == pytest.approx(0.5)
    assert inventory_ratio(10.0, 0.0) == 0.0


def test_no_quotes_on_broken_book():
    assert quotes(bb=0.0, ba=0.0).bid is None
    assert quotes(bb=0.1005, ba=0.0995).bid is None  # перевёрнутая книга


def test_tight_market_quotes_deeper_but_still_profitable():
    # спред книги 2 тика: внутри него места нет, бот котирует ГЛУБЖЕ рынка,
    # сохраняя прибыльный собственный спред и не пересекая книгу
    q = quotes(mid=0.1, bb=0.09999, ba=0.10001)
    assert q.bid is not None and q.ask is not None
    assert q.bid < 0.09999 and q.ask > 0.10001
    assert (q.ask - q.bid) / 0.1 >= 2 * MIN_HALF - 1e-9


def test_qty_respects_min_order_amt():
    spec = InstrumentSpec("X", 0.0001, 0.1, min_order_qty=1.0, min_order_amt=50.0)
    q = compute_quotes(0.1, 0.0995, 0.1005, spec, MIN_HALF, 1.0, 0.0, 0.6,
                       order_notional=10.0)  # 10 USDT < minOrderAmt 50
    assert q.bid is None and q.ask is None


def test_needs_reprice_lifetime_guard():
    # цена ушла на 5 тиков, но ордер живёт меньше min lifetime — не трогаем
    assert not needs_reprice(0.1000, 0.1005, 0.0001, 2, order_age_sec=1.0,
                             min_lifetime_sec=5.0)
    assert needs_reprice(0.1000, 0.1005, 0.0001, 2, order_age_sec=6.0,
                         min_lifetime_sec=5.0)
    # ушла на 1 тик — меньше порога, не переставляем даже старый ордер
    assert not needs_reprice(0.1000, 0.1001, 0.0001, 2, order_age_sec=60.0,
                             min_lifetime_sec=5.0)
    # снять сторону нужно немедленно, независимо от возраста
    assert needs_reprice(0.1000, None, 0.0001, 2, order_age_sec=0.0,
                         min_lifetime_sec=5.0)
    # ордера нет, а котировка нужна — ставим
    assert needs_reprice(None, 0.1000, 0.0001, 2, order_age_sec=0.0,
                         min_lifetime_sec=5.0)
