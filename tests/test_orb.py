from datetime import timedelta

from bot.config import OrbConfig
from bot.strategies import LONG, SHORT, DayCounters, StrategyCoordinator, build_opening_range, evaluate_orb
from conftest import ct, series

DAY = (2026, 12, 28)


def orb_day(breakout="long", or_high=20050, or_low=20010, after=None):
    """Pre-market + 3 opening-range bars (08:30, 08:35, 08:40) + following bars."""
    rows_pre = [(20000, 20005, 19995, 20000)] * 2
    pre = series(ct(*DAY, 8, 20), rows_pre)
    mid = (or_high + or_low) / 2
    rng = series(ct(*DAY, 8, 30), [
        (mid, or_high, mid - 5, mid),
        (mid, mid + 5, or_low, mid),
        (mid, mid + 5, mid - 5, mid),
    ])
    if after is None:
        if breakout == "long":
            after = [(mid, or_high + 12, mid, or_high + 10)]
        elif breakout == "short":
            after = [(mid, mid, or_low - 12, or_low - 10)]
        else:
            after = [(mid, mid + 5, mid - 5, mid)]
    post = series(ct(*DAY, 8, 45), after)
    return pre + rng + post


def test_opening_range_built_from_three_bars():
    bars = orb_day()
    r = build_opening_range(bars, bars[-1].start.date(), OrbConfig())
    assert r is not None and r.bars == 3
    assert r.high == 20050 and r.low == 20010


def test_orb_long_breakout():
    ev = evaluate_orb(orb_day("long"), OrbConfig())
    s = ev.signal
    assert s is not None, ev.notes
    assert s.side == LONG
    assert s.entry == 20060
    assert s.stop == 20015  # opposite side of range (20010) is 50 pts away -> capped at 45
    assert s.target == 20060 + 2 * 45


def test_orb_short_breakdown():
    ev = evaluate_orb(orb_day("short"), OrbConfig())
    s = ev.signal
    assert s is not None, ev.notes
    assert s.side == SHORT
    assert s.entry == 20000
    assert s.stop == 20045  # capped 45 pts above
    assert s.target == 20000 - 90


def test_orb_stop_at_opposite_side_when_within_cap():
    # range 30 pts, breakout close just above high -> stop at range low
    bars = orb_day("long", or_high=20040, or_low=20010, after=[(20020, 20043, 20020, 20042)])
    s = evaluate_orb(bars, OrbConfig()).signal
    assert s is not None
    assert s.stop == 20010
    assert s.target == 20042 + 2 * 32


def test_orb_no_signal_inside_range():
    assert evaluate_orb(orb_day("none"), OrbConfig()).signal is None


def test_orb_skips_narrow_range():
    bars = orb_day("long", or_high=20020, or_low=20010, after=[(20015, 20030, 20015, 20028)])
    ev = evaluate_orb(bars, OrbConfig())
    assert ev.signal is None
    assert any("narrow" in n for n in ev.notes)


def test_orb_skips_wide_range():
    bars = orb_day("long", or_high=20150, or_low=20010, after=[(20100, 20170, 20100, 20160)])
    ev = evaluate_orb(bars, OrbConfig())
    assert ev.signal is None
    assert any("wide" in n for n in ev.notes)


def test_orb_respects_daily_limit():
    ev = evaluate_orb(orb_day("long"), OrbConfig(), trades_today=1)
    assert ev.signal is None


def test_orb_outside_entry_window():
    bars = orb_day("long")
    # extend with flat bars until after 10:30, then a breakout bar closing 10:35
    t = ct(*DAY, 8, 50)
    while t < ct(*DAY, 10, 30):
        bars.append(type(bars[0])(t, 20030, 20035, 20025, 20030, 100))
        t += timedelta(minutes=5)
    bars.append(type(bars[0])(ct(*DAY, 10, 30), 20030, 20070, 20030, 20065, 100))
    ev = evaluate_orb(bars, OrbConfig())
    assert ev.signal is None
    assert any("outside" in n for n in ev.notes)


def test_orb_disabled():
    assert evaluate_orb(orb_day("long"), OrbConfig(enabled=False)).signal is None


def test_coordinator_blocks_when_position_open():
    c = StrategyCoordinator(OrbConfig(), __import__("bot.config", fromlist=["PullbackConfig"]).PullbackConfig())
    sig, notes = c.evaluate(orb_day("long"), DayCounters(), position_open=True)
    assert sig is None
    assert any("single position" in n for n in notes)


def test_coordinator_returns_orb_signal():
    from bot.config import PullbackConfig
    c = StrategyCoordinator(OrbConfig(), PullbackConfig())
    sig, _ = c.evaluate(orb_day("long"), DayCounters(), position_open=False)
    assert sig is not None and sig.strategy == "ORB"
