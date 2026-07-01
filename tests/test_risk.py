from bot.risk import RiskConfig, RiskEngine, RiskLevel


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


CFG = RiskConfig(
    daily_stop_usdt=4.5,       # 3% от 150
    pause_sigma_ratio=4.0,
    crash_move_pct=0.015,
    crash_window_sec=10,
    halt_move_pct=0.05,
    pause_cooldown_sec=60,
    book_staleness_sec=5.0,
    max_consecutive_errors=5,
)


def make():
    clock = FakeClock()
    return RiskEngine(CFG, clock=clock), clock


def test_normal_in_calm_market():
    r, _ = make()
    r.on_mid(0.1)
    assert r.evaluate(1.0, 0.0, 0.1) is RiskLevel.NORMAL


def test_daily_stop_halts_and_is_absorbing():
    r, clock = make()
    assert r.evaluate(1.0, -4.5, 0.1) is RiskLevel.HALT
    assert "дневной стоп" in r.halt_reason
    # из HALT нет выхода, даже если PnL "починился"
    clock.t += 10_000
    assert r.evaluate(1.0, 100.0, 0.1) is RiskLevel.HALT


def test_crash_move_pauses_then_recovers():
    r, clock = make()
    r.on_mid(0.100)
    clock.t += 5
    r.on_mid(0.098)  # -2% за 5с > 1.5%
    assert r.evaluate(1.0, 0.0, 0.1) is RiskLevel.PAUSE
    # тишина в течение cooldown — возвращаемся к котированию
    clock.t += 61
    r._mids.clear()
    r.on_mid(0.098)
    assert r.evaluate(1.0, 0.0, 0.1) is RiskLevel.NORMAL


def test_halt_on_flash_crash():
    r, clock = make()
    r.on_mid(0.100)
    clock.t += 3
    r.on_mid(0.094)  # -6% за 3с
    assert r.evaluate(1.0, 0.0, 0.1) is RiskLevel.HALT


def test_sigma_spike_pauses():
    r, _ = make()
    r.on_mid(0.1)
    assert r.evaluate(5.0, 0.0, 0.1) is RiskLevel.PAUSE


def test_stale_book_pauses():
    r, _ = make()
    r.on_mid(0.1)
    assert r.evaluate(1.0, 0.0, book_age_sec=6.0) is RiskLevel.PAUSE


def test_consecutive_errors_halt():
    r, _ = make()
    for _ in range(4):
        r.on_error()
    assert r.level is RiskLevel.NORMAL
    r.on_success()  # успех сбрасывает счётчик
    for _ in range(5):
        r.on_error()
    assert r.level is RiskLevel.HALT
