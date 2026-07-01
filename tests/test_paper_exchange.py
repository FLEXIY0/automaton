import pytest

from bot.paper_exchange import PaperExchange


def make():
    return PaperExchange(maker_fee=0.001, clock=lambda: 0.0)


def test_bid_fills_only_on_strictly_lower_trade():
    ex = make()
    ex.place("Buy", price=0.1000, qty=100.0)
    # сделка ровно по нашей цене НЕ исполняет (консервативная модель очереди)
    assert ex.on_public_trade(0.1000, 50.0, taker_side="Sell") == []
    fills = ex.on_public_trade(0.0999, 50.0, taker_side="Sell")
    assert len(fills) == 1 and fills[0].qty == 50.0
    assert ex.base_qty == pytest.approx(50.0)
    # cash: -50*0.1 - fee
    assert ex.cash_usdt == pytest.approx(-(50 * 0.1) - 50 * 0.1 * 0.001)


def test_ask_fills_on_strictly_higher_trade():
    ex = make()
    ex.base_qty = 100.0
    ex.place("Sell", price=0.1010, qty=100.0)
    assert ex.on_public_trade(0.1010, 30.0, taker_side="Buy") == []
    fills = ex.on_public_trade(0.1012, 30.0, taker_side="Buy")
    assert len(fills) == 1
    assert ex.base_qty == pytest.approx(70.0)
    assert ex.cash_usdt == pytest.approx(30 * 0.101 - 30 * 0.101 * 0.001)


def test_buy_side_taker_does_not_hit_bids():
    ex = make()
    ex.place("Buy", price=0.1000, qty=100.0)
    assert ex.on_public_trade(0.0990, 50.0, taker_side="Buy") == []


def test_partial_then_full_fill_removes_order():
    ex = make()
    o = ex.place("Buy", price=0.1000, qty=100.0)
    ex.on_public_trade(0.0999, 60.0, taker_side="Sell")
    assert ex.orders[o.order_id].remaining == pytest.approx(40.0)
    ex.on_public_trade(0.0999, 60.0, taker_side="Sell")
    assert o.order_id not in ex.orders
    assert ex.base_qty == pytest.approx(100.0)


def test_round_trip_pnl_positive_after_fees():
    ex = make()
    ex.place("Buy", price=0.1000, qty=100.0)
    ex.on_public_trade(0.0999, 100.0, taker_side="Sell")
    ex.place("Sell", price=0.1004, qty=100.0)  # спред 0.4% > 0.2% комиссий
    ex.on_public_trade(0.1005, 100.0, taker_side="Buy")
    assert ex.base_qty == pytest.approx(0.0)
    gross = 100 * (0.1004 - 0.1000)
    fees = 100 * 0.1000 * 0.001 + 100 * 0.1004 * 0.001
    assert ex.equity_usdt(mid=0.1002) == pytest.approx(gross - fees)
    assert ex.equity_usdt(mid=0.1002) > 0


def test_order_to_trade_ratio():
    ex = make()
    for _ in range(10):
        oid = ex.place("Buy", 0.1, 10.0).order_id
        ex.cancel(oid)
    assert ex.stats.order_to_trade == 20.0  # 10 постановок + 10 отмен, 0 сделок
    ex.place("Buy", 0.1, 10.0)
    ex.on_public_trade(0.09, 10.0, "Sell")
    assert ex.stats.order_to_trade == pytest.approx(21.0)


def test_cancel_all():
    ex = make()
    ex.place("Buy", 0.1, 10.0)
    ex.place("Sell", 0.2, 10.0)
    assert ex.cancel_all() == 2
    assert not ex.orders
