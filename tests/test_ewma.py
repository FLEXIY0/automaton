import random

from bot.ewma import EwmaVol, VolMonitor


def test_sigma_grows_on_shock_and_decays():
    v = EwmaVol(lam=0.9)
    for _ in range(50):
        v.update(0.0001)
    calm = v.sigma
    v.update(0.05)  # шок
    assert v.sigma > calm * 10
    shocked = v.sigma
    for _ in range(50):
        v.update(0.0001)
    assert v.sigma < shocked / 5  # затухает без новых шоков


def test_monitor_ratio_reacts_faster_on_short_window():
    m = VolMonitor(lambda_short=0.9, lambda_long=0.999)
    rng = random.Random(42)
    mid = 0.1
    for _ in range(300):
        mid *= 1 + rng.gauss(0, 0.0005)
        m.on_mid(mid)
    assert m.warmed_up
    base = m.sigma_ratio
    for _ in range(10):
        mid *= 1.01  # резкий тренд
        m.on_mid(mid)
    assert m.sigma_ratio > base * 2


def test_ratio_is_one_before_warmup():
    m = VolMonitor(0.9, 0.999)
    m.on_mid(0.1)
    m.on_mid(0.101)
    assert m.sigma_ratio == 1.0
