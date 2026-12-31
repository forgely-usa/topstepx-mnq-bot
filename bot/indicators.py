"""Pure-Python indicators and MNQ price helpers (no pandas / numpy needed).

All functions are deterministic and side-effect free so they are easy to unit test.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")

# MNQ contract specs (also returned by /api/Contract/search: tickSize 0.25, tickValue 0.5)
MNQ_TICK_SIZE = 0.25
MNQ_TICK_VALUE = 0.50
MNQ_POINT_VALUE = 2.00  # $ per point per contract

RTH_OPEN_CT = time(8, 30)


@dataclass(frozen=True)
class Bar:
    """One OHLCV bar. ``start`` is the bar's OPEN time (timezone-aware)."""

    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def end(self, minutes: int = 5) -> datetime:
        return self.start + timedelta(minutes=minutes)

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open


# --------------------------------------------------------------------------- ticks
def _dec(x: float) -> Decimal:
    return Decimal(str(x))


def round_to_tick(price: float, tick_size: float = MNQ_TICK_SIZE) -> float:
    """Round to the nearest valid tick."""
    ticks = (_dec(price) / _dec(tick_size)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return float(ticks * _dec(tick_size))


def floor_to_tick(price: float, tick_size: float = MNQ_TICK_SIZE) -> float:
    ticks = (_dec(price) / _dec(tick_size)).to_integral_value(rounding=ROUND_FLOOR)
    return float(ticks * _dec(tick_size))


def ceil_to_tick(price: float, tick_size: float = MNQ_TICK_SIZE) -> float:
    ticks = (_dec(price) / _dec(tick_size)).to_integral_value(rounding=ROUND_CEILING)
    return float(ticks * _dec(tick_size))


def price_to_ticks(distance: float, tick_size: float = MNQ_TICK_SIZE) -> int:
    """Convert a price distance to a whole number of ticks (rounded to nearest)."""
    return int((abs(_dec(distance)) / _dec(tick_size)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def points_to_usd(points: float, contracts: int, point_value: float = MNQ_POINT_VALUE) -> float:
    return points * point_value * contracts


# --------------------------------------------------------------------------- EMA
def ema_series(values: Sequence[float], period: int) -> list[float | None]:
    """EMA seeded with the SMA of the first ``period`` values.

    Returns a list the same length as ``values``; entries before the seed are None.
    """
    if period <= 0:
        raise ValueError("period must be positive")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def ema(values: Sequence[float], period: int) -> float | None:
    s = ema_series(values, period)
    return s[-1] if s else None


# --------------------------------------------------------------------------- ATR
def true_ranges(bars: Sequence[Bar]) -> list[float]:
    trs: list[float] = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b.high - b.low)
        else:
            pc = bars[i - 1].close
            trs.append(max(b.high - b.low, abs(b.high - pc), abs(b.low - pc)))
    return trs


def atr_series(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    """Wilder's ATR. Seeded with the simple average of the first ``period`` true ranges."""
    if period <= 0:
        raise ValueError("period must be positive")
    trs = true_ranges(bars)
    out: list[float | None] = [None] * len(bars)
    if len(trs) < period:
        return out
    prev = sum(trs[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(trs)):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def atr(bars: Sequence[Bar], period: int = 14) -> float | None:
    s = atr_series(bars, period)
    return s[-1] if s else None


# --------------------------------------------------------------------------- VWAP
def session_vwap_series(
    bars: Sequence[Bar],
    session_open: time = RTH_OPEN_CT,
    tz: ZoneInfo = CT,
) -> list[float | None]:
    """Session VWAP anchored at ``session_open`` (default 8:30 AM CT, NY RTH open).

    * Resets every calendar day (CT) at the first bar whose open time >= session_open.
    * Bars before the session open on a given day return None (VWAP not defined yet).
    * Typical price = (high + low + close) / 3, weighted by volume.
    """
    out: list[float | None] = []
    cum_pv = 0.0
    cum_v = 0.0
    current_day = None
    for b in bars:
        local = b.start.astimezone(tz)
        if local.time() < session_open:
            out.append(None)
            continue
        if local.date() != current_day:
            current_day = local.date()
            cum_pv = 0.0
            cum_v = 0.0
        typical = (b.high + b.low + b.close) / 3.0
        vol = float(b.volume or 0.0)
        cum_pv += typical * vol
        cum_v += vol
        out.append(cum_pv / cum_v if cum_v > 0 else typical)
    return out


def session_vwap(bars: Sequence[Bar], session_open: time = RTH_OPEN_CT) -> float | None:
    s = session_vwap_series(bars, session_open)
    return s[-1] if s else None


def sorted_bars(bars: Iterable[Bar]) -> list[Bar]:
    return sorted(bars, key=lambda b: b.start)
