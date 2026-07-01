"""Персистентное состояние: дневной PnL и kill-switch.

Флаг halted переживает перезапуск процесса: сработавший дневной стоп нельзя
обойти рестартом. Сброс — только руками: удалить поле "halted" из файла,
осознанно перечитав причину.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib


class DailyState:
    def __init__(self, path: str | pathlib.Path) -> None:
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data: dict = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                # Битый файл — считаем состояние чистым, но сам файл не трём.
                self.data = {}
        self._roll_day()

    @staticmethod
    def _today() -> str:
        return dt.datetime.now(dt.timezone.utc).date().isoformat()

    def _roll_day(self) -> None:
        if self.data.get("date") != self._today():
            self.data = {
                "date": self._today(),
                "daily_pnl_usdt": 0.0,
                "halted": self.data.get("halted"),  # HALT не сбрасывается сменой суток
            }
            self.save()

    @property
    def halted(self) -> str | None:
        return self.data.get("halted")

    def set_halted(self, reason: str) -> None:
        self.data["halted"] = reason
        self.save()

    @property
    def daily_pnl(self) -> float:
        self._roll_day()
        return float(self.data.get("daily_pnl_usdt", 0.0))

    def set_daily_pnl(self, value: float) -> None:
        self._roll_day()
        self.data["daily_pnl_usdt"] = value
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
