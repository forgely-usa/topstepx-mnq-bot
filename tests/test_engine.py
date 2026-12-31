"""Engine-level tests: dry-run never sends orders, practice lock blocks live start."""

import csv
from datetime import timedelta

import pytest

from bot.client import SIDE_BUY, SIDE_SELL
from bot.config import load_config
from bot.journal import TradeJournal
from bot.main import TradingBot, bars_from_api
from bot.strategies import Signal
from conftest import ct
from test_orb import orb_day


class FakeClient:
    def __init__(self, accounts, positions=None):
        self.accounts = accounts
        self.positions = positions or []
        self.orders_placed = []
        self.dry_run = True

    def authenticate(self):
        return "tok"

    def search_accounts(self, only_active=True):
        return self.accounts

    def find_active_contract(self, symbol="MNQ", live=False):
        return {"id": "CON.F.US.MNQ.H27", "name": "MNQH7", "tickSize": 0.25, "tickValue": 0.5}

    def place_market_order(self, *a, **k):
        self.orders_placed.append(("market", a))
        return {"orderId": 1, "success": True}

    def place_stop_order(self, *a, **k):
        self.orders_placed.append(("stop", a))
        return {"orderId": 2, "success": True}

    def place_limit_order(self, *a, **k):
        self.orders_placed.append(("limit", a))
        return {"orderId": 3, "success": True}

    def search_open_positions(self, account_id):
        return self.positions

    def search_open_orders(self, account_id):
        return []

    def search_trades(self, *a, **k):
        return []

    def cancel_order(self, *a):
        return {"success": True}

    def close_contract(self, *a):
        self.orders_placed.append(("close", a))
        return {"success": True}


def make_bot(tmp_path, dry_run, accounts):
    cfg = load_config(root=tmp_path, environ={"DRY_RUN": "true" if dry_run else "false"})
    cfg.secrets.dry_run = dry_run
    cfg.runtime.log_dir = str(tmp_path / "logs")
    client = FakeClient(accounts)
    clock = {"now": ct(2026, 12, 28, 8, 50) + timedelta(seconds=10)}
    bot = TradingBot(cfg, client, TradeJournal(cfg.log_path), clock=lambda: clock["now"], sleeper=lambda s: None)
    return bot, client, clock


PRAC = [{"id": 2, "name": "PRAC-V2-111-222", "canTrade": True, "simulated": True, "balance": 150000}]
COMBINE = [{"id": 1, "name": "150KTC-V2-111-222", "canTrade": True, "simulated": True, "balance": 150000}]


def test_dry_run_orb_entry_and_exit_simulated(tmp_path):
    bot, client, clock = make_bot(tmp_path, True, PRAC)
    bot.setup()
    bars = orb_day("long")
    bot.bars = bars
    bot.last_price = bars[-1].close
    sig, _ = bot.coordinator.evaluate(bars, bot.counters, False)
    assert sig is not None and sig.strategy == "ORB"
    bot.enter(sig)
    assert bot.trade is not None
    assert bot.trade.size == 2
    assert client.orders_placed == []  # dry run sends nothing
    assert bot.counters.orb_trades == 1 and bot.counters.total_trades == 1

    # next bar hits the target
    t = bot.trade
    nxt_start = bars[-1].start + timedelta(minutes=5)
    bot.bars = bars + [type(bars[0])(nxt_start, t.entry, t.target + 1, t.entry - 1, t.target, 100)]
    bot.manage_dry_run_trade()
    assert bot.trade is None
    assert bot.sim_realized == pytest.approx((t.target - t.entry) * 2 * 2)

    rows = list(csv.DictReader((tmp_path / "logs" / "trades.csv").open()))
    events = [r["event"] for r in rows]
    assert "DRY_RUN_ENTRY" in events and "DRY_RUN_EXIT" in events


def test_dry_run_stop_first_when_both_touched(tmp_path):
    bot, client, clock = make_bot(tmp_path, True, PRAC)
    bot.setup()
    bars = orb_day("long")
    sig, _ = bot.coordinator.evaluate(bars, bot.counters, False)
    bot.enter(sig)
    t = bot.trade
    nxt = bars[-1].start + timedelta(minutes=5)
    bot.bars = bars + [type(bars[0])(nxt, t.entry, t.target + 5, t.stop - 5, t.entry, 100)]
    bot.manage_dry_run_trade()
    assert bot.trade is None
    assert bot.sim_realized < 0


def test_live_mode_refuses_non_practice_account(tmp_path):
    bot, client, clock = make_bot(tmp_path, False, COMBINE)
    with pytest.raises(SystemExit) as ei:
        bot.setup()
    assert "Practice" in str(ei.value)


def test_live_mode_accepts_practice_account(tmp_path):
    bot, client, clock = make_bot(tmp_path, False, PRAC)
    bot.setup()
    assert bot.account["id"] == 2


def test_live_entry_places_market_stop_and_target(tmp_path):
    bot, client, clock = make_bot(tmp_path, False, PRAC)
    bot.setup()
    client.positions = [{"contractId": "CON.F.US.MNQ.H27", "type": 1, "size": 2, "averagePrice": 20060.0}]
    sig = Signal("ORB", "LONG", 20060.0, 20015.0, 20150.0, ct(2026, 12, 28, 8, 45))
    bot.enter(sig)
    kinds = [k for k, _ in client.orders_placed]
    assert kinds == ["market", "stop", "limit"]
    market_args = client.orders_placed[0][1]
    assert market_args[2] == SIDE_BUY and market_args[3] == 2
    stop_args = client.orders_placed[1][1]
    assert stop_args[2] == SIDE_SELL and stop_args[4] == 20015.0
    assert bot.trade.stop_order_id == 2 and bot.trade.target_order_id == 3


def test_daily_loss_lockout_flattens_live(tmp_path):
    bot, client, clock = make_bot(tmp_path, False, PRAC)
    bot.setup()
    client.positions = [{"contractId": "CON.F.US.MNQ.H27", "type": 1, "size": 2, "averagePrice": 20060.0}]
    sig = Signal("ORB", "LONG", 20060.0, 20015.0, 20150.0, ct(2026, 12, 28, 8, 45))
    bot.enter(sig)
    bot.last_price = 20060.0 - 130  # -130 pts * $2 * 2 = -$520
    bot.risk_check()
    assert bot.risk.locked
    assert ("close", (2, "CON.F.US.MNQ.H27")) in client.orders_placed
    assert bot.trade is None


def test_flatten_at_1500(tmp_path):
    bot, client, clock = make_bot(tmp_path, False, PRAC)
    bot.setup()
    client.positions = [{"contractId": "CON.F.US.MNQ.H27", "type": 2, "size": 2, "averagePrice": 20000.0}]
    sig = Signal("PULLBACK", "SHORT", 20000.0, 20020.0, 19964.0, ct(2026, 12, 28, 9, 30))
    bot.enter(sig)
    clock["now"] = ct(2026, 12, 28, 15, 0)
    bot.risk_check()
    assert ("close", (2, "CON.F.US.MNQ.H27")) in client.orders_placed
    assert bot.trade is None
    assert not bot.risk.can_open_trade(clock["now"], 0, 0, False).allowed


def test_state_persists_counters(tmp_path):
    bot, client, clock = make_bot(tmp_path, True, PRAC)
    bot.setup()
    bars = orb_day("long")
    sig, _ = bot.coordinator.evaluate(bars, bot.counters, False)
    bot.enter(sig)
    bot2, _, _ = make_bot(tmp_path, True, PRAC)
    bot2.setup()
    assert bot2.counters.orb_trades == 1
    assert bot2.trade is not None


def test_bars_from_api_sorts_and_drops_partial():
    now = ct(2026, 12, 28, 8, 50)
    raw = [
        {"t": "2026-12-28T14:45:00+00:00", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10},  # closes 8:50 CT
        {"t": "2026-12-28T14:30:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10},
        {"t": "2026-12-28T14:50:00+00:00", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10},  # still forming
    ]
    bars = bars_from_api(raw, now, 5)
    assert len(bars) == 2
    assert bars[0].start < bars[1].start
