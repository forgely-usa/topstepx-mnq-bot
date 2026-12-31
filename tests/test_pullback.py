from datetime import timedelta

from bot.config import PullbackConfig
from bot.indicators import ema_series, session_vwap_series
from bot.strategies import LONG, SHORT, evaluate_pullback, pullback_stop_points
from conftest import ct, series


def trend_day(direction="up", n_trend=30):
    """Bars from 07:00 CT: steady trend, then a pullback bar and a resumption bar."""
    rows = []
    price = 20000.0
    step = 4.0 if direction == "up" else -4.0
    for _ in range(n_trend):
        o = price
        c = price + step
        rows.append((o, max(o, c) + 1, min(o, c) - 1, c))
        price = c
    bars = series(ct(2026, 12, 28, 7, 0), rows)
    return bars


def append_bar(bars, o, h, l, c):
    last = bars[-1]
    bars.append(type(last)(last.start + timedelta(minutes=5), o, h, l, c, 100))
    return bars


def long_setup():
    bars = trend_day("up")
    closes = [x.close for x in bars]
    fast = ema_series(closes, 9)[-1]
    # pullback bar dips into the EMA zone but the next bar is the signal; craft signal bar
    last_close = bars[-1].close
    # signal bar: opens lower, low touches near fast EMA, closes bullish above fast EMA
    o = last_close - 6
    l = fast - 3
    c = last_close + 2
    h = c + 1
    append_bar(bars, o, h, l, c)
    return bars


def short_setup():
    bars = trend_day("down")
    closes = [x.close for x in bars]
    fast = ema_series(closes, 9)[-1]
    last_close = bars[-1].close
    o = last_close + 6
    h = fast + 3
    c = last_close - 2
    l = c - 1
    append_bar(bars, o, h, l, c)
    return bars


def test_pullback_long_signal():
    bars = long_setup()
    # ensure the signal bar closes inside the morning window
    close_ct = bars[-1].end(5).astimezone(bars[-1].start.tzinfo)
    assert close_ct.hour < 11
    ev = evaluate_pullback(bars, PullbackConfig())
    assert ev.signal is not None, ev.notes
    s = ev.signal
    assert s.side == LONG
    assert s.stop < s.entry < s.target
    risk = s.entry - s.stop
    assert 15 <= risk <= 40.25
    assert abs((s.target - s.entry) - 1.8 * risk) <= 0.5


def test_pullback_short_signal():
    bars = short_setup()
    ev = evaluate_pullback(bars, PullbackConfig())
    assert ev.signal is not None, ev.notes
    s = ev.signal
    assert s.side == SHORT
    assert s.target < s.entry < s.stop


def test_pullback_requires_bullish_close():
    bars = long_setup()
    last = bars[-1]
    # make it bearish but still above fast EMA
    bars[-1] = type(last)(last.start, last.close + 1, last.high, last.low, last.close, last.volume)
    ev = evaluate_pullback(bars, PullbackConfig())
    assert ev.signal is None


def test_pullback_requires_touch_of_zone():
    bars = trend_day("up")
    last_close = bars[-1].close
    # bar stays well above the EMAs: no pullback
    append_bar(bars, last_close + 30, last_close + 36, last_close + 29, last_close + 35)
    ev = evaluate_pullback(bars, PullbackConfig())
    assert ev.signal is None


def test_pullback_daily_limit():
    ev = evaluate_pullback(long_setup(), PullbackConfig(), trades_today=2)
    assert ev.signal is None


def test_pullback_outside_window_and_afternoon_toggle():
    bars = long_setup()
    # shift all bars so the signal bar closes at 12:00 CT (outside morning window)
    shift = ct(2026, 12, 28, 12, 0) - bars[-1].end(5)
    moved = [type(x)(x.start + shift, x.open, x.high, x.low, x.close, x.volume) for x in bars]
    assert evaluate_pullback(moved, PullbackConfig()).signal is None

    shift2 = ct(2026, 12, 28, 13, 0) - bars[-1].end(5)
    moved2 = [type(x)(x.start + shift2, x.open, x.high, x.low, x.close, x.volume) for x in bars]
    assert evaluate_pullback(moved2, PullbackConfig(afternoon_enabled=False)).signal is None
    ev = evaluate_pullback(moved2, PullbackConfig(afternoon_enabled=True))
    assert ev.signal is not None, ev.notes


def test_stop_points_clamped():
    cfg = PullbackConfig()
    assert pullback_stop_points(2.0, cfg) == 15.0
    assert pullback_stop_points(100.0, cfg) == 40.0
    assert pullback_stop_points(20.0, cfg) == 30.0


def test_vwap_available_for_setup():
    bars = long_setup()
    assert session_vwap_series(bars)[-1] is not None
