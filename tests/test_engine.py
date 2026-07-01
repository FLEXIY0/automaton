"""Интеграционный прогон движка на синтетических данных, без сети."""
import pathlib
import time

import pytest

from bot.config import load_config
from bot.engine import PaperEngine
from bot.quoter import InstrumentSpec

SPEC = InstrumentSpec("TESTUSDT", tick_size=0.0001, qty_step=0.1,
                      min_order_qty=1.0, min_order_amt=1.0)


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg_src = pathlib.Path(__file__).resolve().parent.parent / "config.yaml"
    cfg = load_config(cfg_src)
    cfg.raw["runtime"]["state_file"] = str(tmp_path / "state.json")
    return PaperEngine(cfg, "TESTUSDT", SPEC)


def feed_book(eng, bid=0.0995, ask=0.1005):
    book = eng.ws.book
    book.apply("snapshot", {"b": [[str(bid), "1000"]], "a": [[str(ask), "1000"]]},
               now=time.monotonic())
    eng._on_book(book)
    return book


def warmup(eng):
    for i in range(150):  # прогрев EWMA
        drift = 1 + (0.0001 if i % 2 else -0.0001)
        feed_book(eng, 0.0995 * drift, 0.1005 * drift)


def test_requote_places_both_sides_and_respects_lifetime(engine):
    warmup(engine)
    book = feed_book(engine)
    engine._requote(book, book.mid, now=time.monotonic())
    assert engine.exchange.open_order("Buy") is not None
    assert engine.exchange.open_order("Sell") is not None
    placed = engine.exchange.stats.orders_placed

    # немедленный повторный цикл не трогает свежие ордера (order-to-trade guard)
    engine._requote(book, book.mid, now=time.monotonic())
    assert engine.exchange.stats.orders_placed == placed


def test_fill_flows_into_pnl(engine):
    warmup(engine)
    book = feed_book(engine)
    engine._requote(book, book.mid, now=time.monotonic())
    bid = engine.exchange.open_order("Buy")
    engine._on_trade(bid.price - 0.0001, bid.qty, "Sell")
    assert engine.exchange.base_qty == pytest.approx(bid.qty)
    assert engine._daily_pnl(book.mid) != 0.0


def test_halted_state_blocks_start(engine, caplog):
    engine.state.set_halted("тестовая причина")
    import asyncio
    asyncio.run(engine.run())
    assert engine.exchange.stats.orders_placed == 0
