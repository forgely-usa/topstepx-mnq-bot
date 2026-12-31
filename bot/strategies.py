"""Trading strategies and the single-position coordinator.

Strategy A - NY Opening Range Breakout (ORB)
Strategy B - VWAP / EMA trend pullback

Both strategies work on CLOSED 5-minute bars. A bar's ``start`` is its open time, so the
bar that opens at 08:40 CT closes at 08:45 CT. Entry windows are evaluated on the bar's
CLOSE time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Sequence

from .config import OrbConfig, PullbackConfig
from .indicators import (
    CT,
    Bar,
    atr_series,
    ceil_to_tick,
    ema_series,
    floor_to_tick,
    session_vwap_series,
)

LONG = "LONG"
SHORT = "SHORT"


@dataclass
class Signal:
    strategy: str          # "ORB" or "PULLBACK"
    side: str              # LONG / SHORT
    entry: float           # reference price (signal bar close)
    stop: float
    target: float
    bar_start: datetime
    reason: str = ""

    @property
    def stop_points(self) -> float:
        return abs(self.entry - self.stop)


@dataclass
class Evaluation:
    """Result of evaluating one strategy on one bar (signal may be None)."""

    strategy: str
    signal: Signal | None = None
    notes: list[str] = field(default_factory=list)


def _ct(dt: datetime) -> datetime:
    return dt.astimezone(CT)


def bar_close_ct(bar: Bar, minutes: int = 5) -> datetime:
    return _ct(bar.end(minutes))


def _in_window(t: time, start: time, end: time) -> bool:
    """Window check on a bar CLOSE time: start < t <= end.

    start is exclusive because the bar closing exactly at the window start finished
    before the window opened (e.g. the 08:40-08:45 bar is part of the opening range).
    """
    return start < t <= end


# =========================================================================== ORB
@dataclass
class OpeningRange:
    day: date
    high: float
    low: float
    bars: int

    @property
    def size(self) -> float:
        return self.high - self.low


def _expected_bar_count(start: time, end: time, minutes: int) -> int:
    span = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return max(1, span // minutes)


def build_opening_range(bars: Sequence[Bar], day: date, cfg: OrbConfig, minutes: int = 5) -> OpeningRange | None:
    """Opening range from bars whose open time is in [range_start, range_end)."""
    sel = []
    for b in bars:
        lt = _ct(b.start)
        if lt.date() == day and cfg.range_start_ct <= lt.time() < cfg.range_end_ct:
            sel.append(b)
    expected = _expected_bar_count(cfg.range_start_ct, cfg.range_end_ct, minutes)
    if len(sel) < expected:
        return None
    return OpeningRange(day=day, high=max(b.high for b in sel), low=min(b.low for b in sel), bars=len(sel))


def orb_levels(side: str, entry: float, rng: OpeningRange, cfg: OrbConfig) -> tuple[float, float]:
    """Stop at the opposite side of the range, capped at max_stop_points; target = R multiple."""
    if side == LONG:
        raw_stop = max(rng.low, entry - cfg.max_stop_points)
        stop = floor_to_tick(raw_stop)
        risk = entry - stop
        target = ceil_to_tick(entry + cfg.reward_risk * risk)
    else:
        raw_stop = min(rng.high, entry + cfg.max_stop_points)
        stop = ceil_to_tick(raw_stop)
        risk = stop - entry
        target = floor_to_tick(entry - cfg.reward_risk * risk)
    return stop, target


def evaluate_orb(
    bars: Sequence[Bar],
    cfg: OrbConfig,
    trades_today: int = 0,
    minutes: int = 5,
) -> Evaluation:
    ev = Evaluation("ORB")
    if not cfg.enabled:
        ev.notes.append("ORB disabled")
        return ev
    if not bars:
        return ev
    last = bars[-1]
    close_t = bar_close_ct(last, minutes)
    day = close_t.date()
    if not _in_window(close_t.time(), cfg.entry_start_ct, cfg.entry_end_ct):
        ev.notes.append(f"outside ORB entry window ({close_t:%H:%M} CT close)")
        return ev
    if trades_today >= cfg.max_trades_per_day:
        ev.notes.append("ORB daily trade limit reached")
        return ev
    rng = build_opening_range(bars, day, cfg, minutes)
    if rng is None:
        ev.notes.append("opening range incomplete (missing bars)")
        return ev
    if rng.size < cfg.min_range_points:
        ev.notes.append(f"opening range too narrow ({rng.size:.2f} < {cfg.min_range_points})")
        return ev
    if rng.size > cfg.max_range_points:
        ev.notes.append(f"opening range too wide ({rng.size:.2f} > {cfg.max_range_points})")
        return ev
    vwap = session_vwap_series(bars)[-1]
    if vwap is None:
        ev.notes.append("VWAP not available")
        return ev

    side = None
    if last.close > rng.high and last.close > vwap:
        side = LONG
    elif last.close < rng.low and last.close < vwap:
        side = SHORT
    if side is None:
        ev.notes.append(
            f"no breakout (close {last.close} vs OR {rng.low}-{rng.high}, VWAP {vwap:.2f})"
        )
        return ev
    stop, target = orb_levels(side, last.close, rng, cfg)
    if abs(last.close - stop) < 0.25:
        ev.notes.append("stop distance too small")
        return ev
    ev.signal = Signal(
        strategy="ORB",
        side=side,
        entry=last.close,
        stop=stop,
        target=target,
        bar_start=last.start,
        reason=f"close {last.close} broke OR {'high' if side == LONG else 'low'} "
               f"({rng.low}-{rng.high}), VWAP {vwap:.2f}",
    )
    return ev


# =========================================================================== Pullback
def pullback_stop_points(atr_value: float, cfg: PullbackConfig) -> float:
    pts = cfg.atr_stop_mult * atr_value
    return min(max(pts, cfg.min_stop_points), cfg.max_stop_points)


def pullback_levels(side: str, entry: float, stop_points: float, cfg: PullbackConfig) -> tuple[float, float]:
    if side == LONG:
        stop = floor_to_tick(entry - stop_points)
        target = ceil_to_tick(entry + cfg.reward_risk * (entry - stop))
    else:
        stop = ceil_to_tick(entry + stop_points)
        target = floor_to_tick(entry - cfg.reward_risk * (stop - entry))
    return stop, target


def in_pullback_window(t: time, cfg: PullbackConfig) -> bool:
    # Pullback windows are inclusive of a bar closing exactly at the window start.
    if cfg.entry_start_ct <= t <= cfg.entry_end_ct:
        return True
    if cfg.afternoon_enabled and cfg.afternoon_start_ct <= t <= cfg.afternoon_end_ct:
        return True
    return False


def evaluate_pullback(
    bars: Sequence[Bar],
    cfg: PullbackConfig,
    trades_today: int = 0,
    minutes: int = 5,
) -> Evaluation:
    ev = Evaluation("PULLBACK")
    if not cfg.enabled:
        ev.notes.append("Pullback disabled")
        return ev
    if not bars:
        return ev
    last = bars[-1]
    close_t = bar_close_ct(last, minutes)
    if not in_pullback_window(close_t.time(), cfg):
        ev.notes.append(f"outside pullback entry window ({close_t:%H:%M} CT close)")
        return ev
    if trades_today >= cfg.max_trades_per_day:
        ev.notes.append("pullback daily trade limit reached")
        return ev

    closes = [b.close for b in bars]
    fast = ema_series(closes, cfg.ema_fast)[-1]
    slow = ema_series(closes, cfg.ema_slow)[-1]
    atr_v = atr_series(bars, cfg.atr_period)[-1]
    vwap = session_vwap_series(bars)[-1]
    if fast is None or slow is None or atr_v is None or vwap is None:
        ev.notes.append("indicators warming up")
        return ev

    tol = cfg.zone_tolerance_points
    zone_low = min(vwap, fast, slow) - tol
    zone_high = max(vwap, fast, slow) + tol

    side = None
    if fast > slow and last.close > vwap:
        touched = last.low <= zone_high and last.high >= zone_low
        if touched and last.is_bullish and last.close > fast:
            side = LONG
    elif fast < slow and last.close < vwap:
        touched = last.high >= zone_low and last.low <= zone_high
        if touched and last.is_bearish and last.close < fast:
            side = SHORT
    if side is None:
        ev.notes.append(
            f"no pullback setup (EMA{cfg.ema_fast} {fast:.2f}, EMA{cfg.ema_slow} {slow:.2f}, VWAP {vwap:.2f})"
        )
        return ev

    stop_pts = pullback_stop_points(atr_v, cfg)
    stop, target = pullback_levels(side, last.close, stop_pts, cfg)
    ev.signal = Signal(
        strategy="PULLBACK",
        side=side,
        entry=last.close,
        stop=stop,
        target=target,
        bar_start=last.start,
        reason=(
            f"{side.lower()} pullback: EMA{cfg.ema_fast} {fast:.2f} / EMA{cfg.ema_slow} {slow:.2f}, "
            f"VWAP {vwap:.2f}, ATR {atr_v:.2f}, stop {stop_pts:.2f} pts"
        ),
    )
    return ev


# =========================================================================== coordinator
@dataclass
class DayCounters:
    day: date | None = None
    orb_trades: int = 0
    pullback_trades: int = 0
    total_trades: int = 0

    def roll(self, day: date) -> None:
        if self.day != day:
            self.day = day
            self.orb_trades = 0
            self.pullback_trades = 0
            self.total_trades = 0

    def record(self, strategy: str) -> None:
        self.total_trades += 1
        if strategy == "ORB":
            self.orb_trades += 1
        elif strategy == "PULLBACK":
            self.pullback_trades += 1


class StrategyCoordinator:
    """Runs enabled strategies and returns at most ONE signal per bar.

    Guarantees the strategies never fight each other:
      * nothing is returned while a position is open or an entry is pending;
      * if both strategies fire on the same bar in OPPOSITE directions, both are skipped;
      * if both fire in the same direction, ORB takes priority (it is the earlier setup).
    """

    def __init__(self, orb_cfg: OrbConfig, pullback_cfg: PullbackConfig, minutes: int = 5):
        self.orb_cfg = orb_cfg
        self.pullback_cfg = pullback_cfg
        self.minutes = minutes

    def evaluate(
        self,
        bars: Sequence[Bar],
        counters: DayCounters,
        position_open: bool,
    ) -> tuple[Signal | None, list[str]]:
        notes: list[str] = []
        if position_open:
            return None, ["position open - no new entries (single position at a time)"]
        orb_ev = evaluate_orb(bars, self.orb_cfg, counters.orb_trades, self.minutes)
        pb_ev = evaluate_pullback(bars, self.pullback_cfg, counters.pullback_trades, self.minutes)
        notes += [f"ORB: {n}" for n in orb_ev.notes]
        notes += [f"PULLBACK: {n}" for n in pb_ev.notes]
        a, b = orb_ev.signal, pb_ev.signal
        if a and b:
            if a.side != b.side:
                notes.append("ORB and PULLBACK disagree on direction - skipping both")
                return None, notes
            notes.append("both strategies agree - taking ORB signal")
            return a, notes
        return (a or b), notes
