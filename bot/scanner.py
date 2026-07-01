"""Сканер пар: где на Bybit Spot мейкинг математически возможен прямо сейчас.

Фильтры:
  1) спред >= min_spread_pct (круг комиссий + запас) — иначе пара мертва;
  2) объём 24h >= порога — иначе исполнения не дождёмся;
  3) спред >= min_spread_ticks тиков — иначе внутри спреда нет места;
  4) не в чёрном списке.
"""
from __future__ import annotations

from dataclasses import dataclass

import aiohttp

from .quoter import InstrumentSpec


@dataclass(frozen=True)
class PairCandidate:
    symbol: str
    spread_pct: float
    spread_ticks: float
    volume_24h_usdt: float
    last_price: float
    spec: InstrumentSpec


async def _get_json(session: aiohttp.ClientSession, url: str, params: dict) -> dict:
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
        r.raise_for_status()
        data = await r.json(content_type=None)
    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit API error: {data.get('retCode')} {data.get('retMsg')}")
    return data


async def fetch_instruments(session: aiohttp.ClientSession, rest_url: str) -> dict[str, InstrumentSpec]:
    specs: dict[str, InstrumentSpec] = {}
    cursor = ""
    while True:
        params = {"category": "spot", "limit": "1000"}
        if cursor:
            params["cursor"] = cursor
        data = await _get_json(session, f"{rest_url}/v5/market/instruments-info", params)
        result = data["result"]
        for item in result.get("list", []):
            if item.get("status") != "Trading":
                continue
            lot = item["lotSizeFilter"]
            specs[item["symbol"]] = InstrumentSpec(
                symbol=item["symbol"],
                tick_size=float(item["priceFilter"]["tickSize"]),
                qty_step=float(lot["basePrecision"]),
                min_order_qty=float(lot["minOrderQty"]),
                min_order_amt=float(lot.get("minOrderAmt", 1.0)),
            )
        cursor = result.get("nextPageCursor") or ""
        if not cursor:
            break
    return specs


async def scan_pairs(cfg) -> list[PairCandidate]:
    rest = cfg["exchange"]["rest_url"]
    sc = cfg["scanner"]
    blacklist = set(sc.get("blacklist") or [])

    async with aiohttp.ClientSession() as session:
        specs = await fetch_instruments(session, rest)
        data = await _get_json(session, f"{rest}/v5/market/tickers", {"category": "spot"})

    out: list[PairCandidate] = []
    for t in data["result"]["list"]:
        symbol = t["symbol"]
        if symbol in blacklist or not symbol.endswith(("USDT", "USDC")):
            continue
        spec = specs.get(symbol)
        if spec is None:
            continue
        try:
            bid, ask = float(t["bid1Price"]), float(t["ask1Price"])
            turnover = float(t["turnover24h"])
        except (KeyError, ValueError):
            continue
        if bid <= 0 or ask <= bid:
            continue
        mid = (bid + ask) / 2
        spread_pct = (ask - bid) / mid
        spread_ticks = (ask - bid) / spec.tick_size

        if spread_pct < float(sc["min_spread_pct"]):
            continue
        if turnover < float(sc["min_volume_24h_usdt"]):
            continue
        if spread_ticks < float(sc["min_spread_ticks"]):
            continue
        # На минимальном депозите пара должна позволять наш номинал ордера.
        if spec.min_order_amt > cfg.order_notional:
            continue

        out.append(PairCandidate(symbol, spread_pct, spread_ticks, turnover, mid, spec))

    out.sort(key=lambda c: -c.spread_pct)
    return out[: int(sc["top_n"])]
