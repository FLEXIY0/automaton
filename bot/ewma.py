"""EWMA-оценка волатильности mid-price.

Это и есть «чистая математика обратной связи без ИИ»: короткая EWMA реагирует
на всплеск волатильности за секунды, длинная задаёт базовый уровень.
Их отношение (sigma_ratio) управляет шириной спреда и эшелонами защиты.
"""
from __future__ import annotations

import math


class EwmaVol:
    def __init__(self, lam: float) -> None:
        if not 0 < lam < 1:
            raise ValueError("lambda должна быть в (0, 1)")
        self.lam = lam
        self.var: float | None = None

    def update(self, ret: float) -> float:
        r2 = ret * ret
        self.var = r2 if self.var is None else self.lam * self.var + (1 - self.lam) * r2
        return self.sigma

    @property
    def sigma(self) -> float:
        return math.sqrt(self.var) if self.var is not None else 0.0


class VolMonitor:
    """Короткая и длинная EWMA на одном потоке mid-price."""

    def __init__(self, lambda_short: float, lambda_long: float) -> None:
        self.short = EwmaVol(lambda_short)
        self.long = EwmaVol(lambda_long)
        self._last_mid: float | None = None
        self.updates = 0

    def on_mid(self, mid: float) -> None:
        if mid <= 0:
            return
        if self._last_mid is not None:
            ret = (mid - self._last_mid) / self._last_mid
            self.short.update(ret)
            self.long.update(ret)
            self.updates += 1
        self._last_mid = mid

    @property
    def warmed_up(self) -> bool:
        # До прогрева отношение волатильностей — шум; не принимаем по нему решений.
        return self.updates >= 100

    @property
    def sigma_ratio(self) -> float:
        if not self.warmed_up or self.long.sigma == 0:
            return 1.0
        return self.short.sigma / self.long.sigma
