"""Загрузка и валидация config.yaml.

Валидация жёсткая: лучше упасть на старте, чем котировать с абсурдными
параметрами.
"""
from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Any

import yaml


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    raw: dict

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def maker_fee(self) -> float:
        return float(self.raw["exchange"]["maker_fee"])

    @property
    def deposit(self) -> float:
        return float(self.raw["capital"]["deposit_usdt"])

    @property
    def order_notional(self) -> float:
        return float(self.raw["capital"]["order_notional_usdt"])

    @property
    def max_inventory_usdt(self) -> float:
        return self.deposit * float(self.raw["capital"]["max_inventory_pct"])

    @property
    def daily_stop_usdt(self) -> float:
        return self.deposit * float(self.raw["risk"]["daily_stop_pct"])

    # Минимальный полуспред, при котором круг сделки не убыточен:
    # полный спред >= 2*maker_fee + min_edge.
    @property
    def min_half_spread(self) -> float:
        return (2 * self.maker_fee + float(self.raw["quoting"]["min_edge"])) / 2


def load_config(path: str | pathlib.Path = "config.yaml") -> Config:
    raw = yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8"))
    _validate(raw)
    return Config(raw=raw)


def _validate(raw: dict) -> None:
    def require(cond: bool, msg: str) -> None:
        if not cond:
            raise ConfigError(msg)

    fee = float(raw["exchange"]["maker_fee"])
    require(0 <= fee < 0.01, "maker_fee вне разумных пределов")

    dep = float(raw["capital"]["deposit_usdt"])
    notional = float(raw["capital"]["order_notional_usdt"])
    require(dep > 0, "deposit_usdt должен быть > 0")
    require(0 < notional <= dep / 4,
            "order_notional_usdt должен быть <= 1/4 депозита: иначе один "
            "ордер съедает весь инвентарный лимит")
    require(0 < float(raw["capital"]["max_inventory_pct"]) <= 0.5,
            "max_inventory_pct должен быть в (0, 0.5]")

    require(0 < float(raw["risk"]["daily_stop_pct"]) <= 0.1,
            "daily_stop_pct должен быть в (0, 0.1]")

    min_spread = float(raw["scanner"]["min_spread_pct"])
    require(min_spread >= 2 * fee,
            "scanner.min_spread_pct меньше круга комиссий: стратегия "
            "математически убыточна на таких парах")

    require(float(raw["quoting"]["min_order_lifetime_sec"]) >= 1.0,
            "min_order_lifetime_sec < 1s — риск бана за order spam")
    require(float(raw["quoting"]["quote_interval_sec"]) >= 0.5,
            "quote_interval_sec < 0.5s — мы «медленный мейкер», это не наш режим")
