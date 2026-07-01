"""Точка входа.

  python main.py scan                 — подобрать пары, где мейкинг возможен сейчас
  python main.py paper --symbol X     — paper-трейдинг на живых данных (без денег)
  python main.py paper                — paper на лучшей паре из сканера

Живой торговли здесь НЕТ — сознательно. Сначала неделя paper-статистики,
потом разговор про реальные ордера.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import pathlib
import signal
import sys

from bot.config import load_config
from bot.engine import PaperEngine
from bot.scanner import scan_pairs


def _setup_logging(log_file: str) -> None:
    pathlib.Path(log_file).parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_file)],
    )


async def cmd_scan(cfg) -> list:
    candidates = await scan_pairs(cfg)
    if not candidates:
        print("Сейчас нет пар, проходящих фильтры. Это нормально: рынок сжался — не торгуем.")
        return []
    print(f"{'ПАРА':<16}{'СПРЕД':>8}{'ТИКОВ':>8}{'ОБЪЁМ 24H':>15}{'ЦЕНА':>14}")
    for c in candidates:
        print(f"{c.symbol:<16}{c.spread_pct:>7.2%}{c.spread_ticks:>8.0f}"
              f"{c.volume_24h_usdt:>15,.0f}{c.last_price:>14.8g}")
    return candidates


async def cmd_paper(cfg, symbol: str | None) -> None:
    candidates = await scan_pairs(cfg)
    if symbol:
        match = [c for c in candidates if c.symbol == symbol]
        if not match:
            print(f"{symbol} не проходит фильтры сканера прямо сейчас — "
                  f"котировать её значит торговать против собственной математики.")
            return
        chosen = match[0]
    else:
        if not candidates:
            print("Нет подходящих пар — paper-сессия не стартует.")
            return
        chosen = candidates[0]

    print(f"Paper-сессия: {chosen.symbol} (спред {chosen.spread_pct:.2%}, "
          f"объём {chosen.volume_24h_usdt:,.0f} USDT/24h). Ctrl+C — остановка.")
    engine = PaperEngine(cfg, chosen.symbol, chosen.spec)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, engine.stop)
        except NotImplementedError:  # Windows
            pass
    await engine.run()


def main() -> None:
    parser = argparse.ArgumentParser(description="Automaton — медленный мейкер Bybit Spot")
    parser.add_argument("command", choices=["scan", "paper"])
    parser.add_argument("--symbol", default=None, help="пара для paper-режима")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    cfg = load_config(args.config)
    _setup_logging(cfg["runtime"]["log_file"])

    try:
        if args.command == "scan":
            asyncio.run(cmd_scan(cfg))
        else:
            asyncio.run(cmd_paper(cfg, args.symbol))
    except Exception as exc:
        print(f"\nОшибка доступа к Bybit API: {exc}\n"
              "Если в ответе упоминается CloudFront/блокировка страны — ваш IP "
              "в юрисдикции, запрещённой для Bybit (США и др.). Запускайте из "
              "разрешённого региона; VPN/прокси через запрещённые страны — "
              "прямой путь к бану аккаунта.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
