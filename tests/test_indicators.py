from datetime import timedelta

from bot.indicators import (
    Bar,
    atr,
    atr_series,
    ema,
    ema_series,
    floor_to_tick,
    ceil_to_tick,
    points_to_usd,
    price_to_ticks,
    round_to_tick,
    session_vwap_series,
)
from conftest import ct, series


def test_round_to_tick():
    assert round_to_tick(20000.12) == 20000.0
    assert round_to_tick(20000.13) == 20000.25
    assert round_to_tick(20000.25) == 20000.25
    assert round_to_tick(20000.37) == 20000.25
    assert round_to_tick(20000.38) == 20000.50
    assert floor_to_tick(20000.24) == 20000.0
    assert ceil_to_tick(20000.01) == 20000.25
    assert price_to_ticks(45) == 180
    assert price_to_ticks(0.5) == 2


def test_mnq_dollar_values():
    assert points_to_usd(1, 1) == 2.0
    assert points_to_usd(45, 2) == 180.0


def test_ema_seed_and_recursion():
    vals = [1, 2, 3, 4, 5, 6]
    s = ema_series(vals, 3)
    assert s[0] is None and s[1] is None
    assert s[2] == 2.0  # SMA seed
    alpha = 2 / 4
    assert abs(s[3] - (alpha * 4 + (1 - alpha) * 2.0)) < 1e-12
    assert ema([1, 2], 3) is None


def test_ema_constant_series():
    assert ema([5.0] * 30, 9) == 5.0
    assert ema([5.0] * 30, 21) == 5.0


def test_atr_wilder():
    start = ct(2026, 12, 28, 8, 30)
    rows = [(10, 12, 9, 11)] * 3  # TR = 3 each after first
    bars = series(start, rows)
    s = atr_series(bars, 3)
    assert s[2] == 3.0
    bars2 = bars + [Bar(start + timedelta(minutes=15), 11, 15, 11, 14, 1)]  # TR = 4
    s2 = atr_series(bars2, 3)
    assert abs(s2[3] - ((3.0 * 2 + 4) / 3)) < 1e-12
    assert atr(bars[:2], 3) is None


def test_session_vwap_resets_at_830_ct():
    pre = series(ct(2026, 12, 28, 8, 20), [(100, 100, 100, 100, 50), (100, 100, 100, 100, 50)])
    rth = series(ct(2026, 12, 28, 8, 30), [
        (10, 12, 8, 10, 100),    # typical 10
        (20, 22, 18, 20, 300),   # typical 20
    ])
    nxt = series(ct(2026, 12, 29, 8, 30), [(30, 30, 30, 30, 10)])
    bars = pre + rth + nxt
    v = session_vwap_series(bars)
    assert v[0] is None and v[1] is None
    assert v[2] == 10.0
    assert abs(v[3] - (10 * 100 + 20 * 300) / 400) < 1e-12
    assert v[4] == 30.0  # new day reset


def test_vwap_zero_volume_falls_back_to_typical():
    bars = series(ct(2026, 12, 28, 8, 30), [(10, 12, 8, 10, 0)])
    assert session_vwap_series(bars)[0] == 10.0
