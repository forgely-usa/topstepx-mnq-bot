import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.indicators import CT, Bar  # noqa: E402


def ct(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=CT)


def bar(start, o, h, l, c, v=100):
    return Bar(start=start, open=o, high=h, low=l, close=c, volume=v)


def series(day_start, rows, minutes=5):
    """rows: list of (o, h, l, c[, v]) starting at day_start."""
    out = []
    t = day_start
    for r in rows:
        v = r[4] if len(r) > 4 else 100
        out.append(bar(t, r[0], r[1], r[2], r[3], v))
        t = t + timedelta(minutes=minutes)
    return out


@pytest.fixture
def mk():
    return series
