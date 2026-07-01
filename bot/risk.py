"""Риск-машина: три эшелона защиты + дневной kill-switch.

Уровни:
  NORMAL — котируем (ширина спреда уже масштабируется волатильностью, эшелон 1);
  PAUSE  — эшелон 2: cancel-all, позицию держим, ждём стабилизации;
  HALT   — эшелон 3 / kill-switch: cancel-all, стоп до ручного сброса.

HALT — поглощающее состояние: из него нет автоматического выхода. Сброс —
только руками (удалить флаг в state-файле), это сознательное решение.
"""
from __future__ import annotations

import enum
import time
from collections import deque
from dataclasses import dataclass


class RiskLevel(enum.Enum):
    NORMAL = "NORMAL"
    PAUSE = "PAUSE"
    HALT = "HALT"


@dataclass(frozen=True)
class RiskConfig:
    daily_stop_usdt: float
    pause_sigma_ratio: float
    crash_move_pct: float
    crash_window_sec: float
    halt_move_pct: float
    pause_cooldown_sec: float
    book_staleness_sec: float
    max_consecutive_errors: int


class RiskEngine:
    def __init__(self, cfg: RiskConfig, clock=time.monotonic) -> None:
        self.cfg = cfg
        self.clock = clock
        self.level = RiskLevel.NORMAL
        self.halt_reason: str | None = None
        self._pause_until = 0.0
        self._mids: deque[tuple[float, float]] = deque()  # (t, mid)
        self._errors = 0

    # --- входящие события -------------------------------------------------

    def on_mid(self, mid: float) -> None:
        now = self.clock()
        self._mids.append((now, mid))
        horizon = now - self.cfg.crash_window_sec
        while self._mids and self._mids[0][0] < horizon:
            self._mids.popleft()

    def on_error(self) -> None:
        self._errors += 1
        if self._errors >= self.cfg.max_consecutive_errors:
            self._halt(f"{self._errors} ошибок подряд: предположения о бирже сломаны")

    def on_success(self) -> None:
        self._errors = 0

    def force_halt(self, reason: str) -> None:
        self._halt(reason)

    # --- оценка -----------------------------------------------------------

    def evaluate(
        self,
        sigma_ratio: float,
        daily_pnl_usdt: float,
        book_age_sec: float,
    ) -> RiskLevel:
        if self.level is RiskLevel.HALT:
            return self.level

        # Kill-switch: главный стоп. Срабатывает раньше всего остального.
        if daily_pnl_usdt <= -self.cfg.daily_stop_usdt:
            self._halt(
                f"дневной стоп: PnL {daily_pnl_usdt:+.2f} USDT <= "
                f"-{self.cfg.daily_stop_usdt:.2f}"
            )
            return self.level

        move = self._window_move()
        if move >= self.cfg.halt_move_pct:
            self._halt(f"обвал: |Δmid| {move:.2%} за {self.cfg.crash_window_sec}s")
            return self.level

        if move >= self.cfg.crash_move_pct or sigma_ratio >= self.cfg.pause_sigma_ratio:
            self._pause(f"пролив: move={move:.2%}, sigma_ratio={sigma_ratio:.1f}")
        elif book_age_sec > self.cfg.book_staleness_sec:
            self._pause(f"стакан устарел на {book_age_sec:.1f}s")

        if self.level is RiskLevel.PAUSE and self.clock() >= self._pause_until:
            self.level = RiskLevel.NORMAL

        return self.level

    # --- внутренности -----------------------------------------------------

    def _window_move(self) -> float:
        if len(self._mids) < 2:
            return 0.0
        first, last = self._mids[0][1], self._mids[-1][1]
        return abs(last - first) / first if first > 0 else 0.0

    def _pause(self, reason: str) -> None:
        self.level = RiskLevel.PAUSE
        # Каждый новый повод продлевает паузу — выходим только из тишины.
        self._pause_until = self.clock() + self.cfg.pause_cooldown_sec
        self.last_pause_reason = reason

    def _halt(self, reason: str) -> None:
        self.level = RiskLevel.HALT
        self.halt_reason = reason
