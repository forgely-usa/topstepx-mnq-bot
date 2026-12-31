"""Main entry point for the TopstepX MNQ bot.

Usage (from the project folder):
    python -m bot.main --check     # verify credentials, list accounts, resolve MNQ; no orders
    python -m bot.main             # run the bot (DRY_RUN from .env, default true)

Bracket handling
----------------
ProjectX supports native bracket objects on /api/Order/place only when the account is set
to "Auto OCO Brackets"; in the default "Position Brackets" mode the docs state the order is
rejected with errorCode 2 but "the rejected order is still created and its ID is returned".
To avoid that trap, the bot places a plain market entry, waits for the position, then places
its own protective STOP order and LIMIT target (an OCO pair managed here: when one side
fills, the other is cancelled). A fallback monitor flattens if price trades through the stop
while the position is still open, and flattens at 15:00 CT.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time as _time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .client import (
    SIDE_BUY,
    SIDE_SELL,
    UNIT_MINUTE,
    ProjectXClient,
    ProjectXError,
)
from .config import BotConfig, ConfigError, load_config
from .indicators import CT, MNQ_POINT_VALUE, Bar, round_to_tick
from .journal import TradeJournal, setup_logging
from .risk import (
    RiskManager,
    check_account_allowed,
    realized_pnl_from_trades,
    select_account,
    unrealized_pnl_usd,
)
from .strategies import LONG, DayCounters, Signal, StrategyCoordinator

log = logging.getLogger("bot.main")


# --------------------------------------------------------------------------- helpers
def parse_api_time(value: str) -> datetime:
    s = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def bars_from_api(raw: list[dict], now: datetime, minutes: int = 5) -> list[Bar]:
    """Convert API bars to Bar objects, sorted ascending, dropping any bar not yet closed.

    The API field 't' is treated as the bar OPEN time.
    """
    out: dict[datetime, Bar] = {}
    for r in raw:
        try:
            b = Bar(
                start=parse_api_time(r["t"]),
                open=float(r["o"]),
                high=float(r["h"]),
                low=float(r["l"]),
                close=float(r["c"]),
                volume=float(r.get("v") or 0),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if b.end(minutes) <= now:
            out[b.start] = b
    return [out[k] for k in sorted(out)]


def session_start_utc(now_ct: datetime) -> datetime:
    """Topstep trading day starts at 17:00 CT (Globex open)."""
    now_ct = now_ct.astimezone(CT)
    start = now_ct.replace(hour=17, minute=0, second=0, microsecond=0)
    if now_ct.hour < 17:
        start -= timedelta(days=1)
    return start


def seconds_until_next_check(now: datetime, bar_minutes: int, delay: float, poll: float) -> float:
    """Sleep time until the next risk poll or the next bar-close evaluation, whichever is first."""
    epoch = now.timestamp()
    step = bar_minutes * 60
    next_bar_eval = (int(epoch // step) + 1) * step + delay
    next_poll = epoch + poll
    return max(0.5, min(next_bar_eval, next_poll) - epoch)


@dataclass
class OpenTrade:
    strategy: str
    side: str
    size: int
    entry: float
    stop: float
    target: float
    opened_at: datetime
    stop_order_id: int | None = None
    target_order_id: int | None = None
    entry_order_id: int | None = None
    missing_stop_checks: int = 0

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["opened_at"] = self.opened_at.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "OpenTrade":
        d = dict(d)
        d["opened_at"] = datetime.fromisoformat(d["opened_at"])
        return cls(**d)


# --------------------------------------------------------------------------- engine
class TradingBot:
    def __init__(self, cfg: BotConfig, client: ProjectXClient, journal: TradeJournal, clock=None, sleeper=None):
        self.cfg = cfg
        self.client = client
        self.journal = journal
        self.clock = clock or (lambda: datetime.now(CT))
        self.sleep = sleeper or _time.sleep
        self.risk = RiskManager(cfg.risk)
        self.coordinator = StrategyCoordinator(cfg.orb, cfg.pullback, cfg.runtime.bar_minutes)
        self.counters = DayCounters()
        self.account: dict | None = None
        self.contract: dict | None = None
        self.trade: OpenTrade | None = None
        self.last_bar_start: datetime | None = None
        self.last_price: float | None = None
        self.sim_realized = 0.0
        self.bars: list[Bar] = []
        self.mode = "DRY_RUN" if cfg.secrets.dry_run else "SIM_ACCOUNT"
        self.flattened_today = False
        self._stop = False

    # ------------------------------------------------------------- setup
    def setup(self) -> None:
        self.client.authenticate()
        accounts = self.client.search_accounts(only_active=True)
        try:
            self.account = select_account(
                accounts, self.cfg.secrets.account_id, self.cfg.secrets.account_name, self.cfg.risk
            )
        except ValueError as exc:
            listing = ", ".join(f"{a.get('id')}={a.get('name')}" for a in accounts)
            raise SystemExit(f"{exc} Accounts: {listing}") from exc
        decision = check_account_allowed(self.account, self.cfg.risk)
        if not decision.allowed:
            if self.cfg.secrets.dry_run:
                log.warning("Account safety check: %s (allowed in DRY_RUN because no orders are sent)", decision.reason)
            else:
                raise SystemExit(f"Refusing to trade: {decision.reason}")
        self.contract = self.client.find_active_contract(self.cfg.symbol, live=self.cfg.api.use_live_data)
        log.info(
            "Account: %s (id %s, balance %s) | Contract: %s (%s) | Mode: %s",
            self.account.get("name"), self.account.get("id"), self.account.get("balance"),
            self.contract.get("id"), self.contract.get("name"), self.mode,
        )
        self._restore_state()

    @property
    def account_id(self) -> int:
        return int(self.account["id"])

    @property
    def contract_id(self) -> str:
        return str(self.contract["id"])

    def _restore_state(self) -> None:
        now = self.clock()
        today = now.astimezone(CT).date()
        self.risk.roll_day(now)
        self.counters.roll(today)
        st = self.journal.state_for_day(today)
        if not st or st.get("mode") != self.mode:
            return
        self.counters.orb_trades = int(st.get("orb_trades", 0))
        self.counters.pullback_trades = int(st.get("pullback_trades", 0))
        self.counters.total_trades = int(st.get("total_trades", 0))
        self.sim_realized = float(st.get("sim_realized", 0.0))
        self.flattened_today = bool(st.get("flattened_today", False))
        if st.get("locked"):
            self.risk.lock(st.get("lock_reason", "locked earlier today"))
        if st.get("open_trade"):
            try:
                self.trade = OpenTrade.from_dict(st["open_trade"])
                log.info("Restored open trade from state: %s", self.trade)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not restore open trade: %s", exc)

    def _save_state(self) -> None:
        self.journal.save_state({
            "day": self.clock().astimezone(CT).date().isoformat(),
            "mode": self.mode,
            "orb_trades": self.counters.orb_trades,
            "pullback_trades": self.counters.pullback_trades,
            "total_trades": self.counters.total_trades,
            "sim_realized": self.sim_realized,
            "locked": self.risk.locked,
            "lock_reason": self.risk.lock_reason,
            "flattened_today": self.flattened_today,
            "open_trade": self.trade.to_dict() if self.trade else None,
        })

    # ------------------------------------------------------------- data
    def fetch_bars(self) -> list[Bar]:
        now = self.clock()
        start = now - timedelta(days=self.cfg.api.history_lookback_days)
        raw = self.client.retrieve_bars(
            self.contract_id, start, now,
            unit=UNIT_MINUTE, unit_number=self.cfg.runtime.bar_minutes,
            limit=5000, live=self.cfg.api.use_live_data, include_partial_bar=False,
        )
        self.bars = bars_from_api(raw, now, self.cfg.runtime.bar_minutes)
        if self.bars:
            self.last_price = self.bars[-1].close
        return self.bars

    # ------------------------------------------------------------- positions / pnl
    def broker_position(self) -> dict | None:
        if self.cfg.secrets.dry_run:
            return None
        for p in self.client.search_open_positions(self.account_id):
            if p.get("contractId") == self.contract_id and int(p.get("size") or 0) != 0:
                return p
        return None

    def position_open(self) -> bool:
        if self.cfg.secrets.dry_run:
            return self.trade is not None
        return self.broker_position() is not None

    def daily_pnl(self) -> float:
        unreal = 0.0
        if self.trade and self.last_price is not None:
            unreal = unrealized_pnl_usd(self.trade.side, self.trade.entry, self.last_price, self.trade.size)
        if self.cfg.secrets.dry_run:
            return round(self.sim_realized + unreal, 2)
        try:
            trades = self.client.search_trades(self.account_id, session_start_utc(self.clock()), self.clock())
            realized = realized_pnl_from_trades(trades, self.contract_id)
        except ProjectXError as exc:
            log.warning("Could not read trades for P&L: %s", exc)
            realized = 0.0
        return round(realized + unreal, 2)

    # ------------------------------------------------------------- orders
    def _exit_side(self, side: str) -> int:
        return SIDE_SELL if side == LONG else SIDE_BUY

    def _tag(self, kind: str) -> str:
        return f"mnqbot-{kind}-{int(_time.time() * 1000)}"

    def enter(self, sig: Signal) -> None:
        size = self.risk.contracts_for_trade()
        now = self.clock()
        dry = self.cfg.secrets.dry_run
        side_code = SIDE_BUY if sig.side == LONG else SIDE_SELL
        log.info("ENTRY %s %s x%d @ ~%s | stop %s target %s | %s",
                 sig.strategy, sig.side, size, sig.entry, sig.stop, sig.target, sig.reason)
        self.journal.write("SIGNAL", now, mode=self.mode, strategy=sig.strategy, side=sig.side,
                           contracts=size, price=sig.entry, stop=sig.stop, target=sig.target,
                           account=self.account.get("name"), contract=self.contract_id, reason=sig.reason)

        entry_price = sig.entry
        entry_order_id = None
        if not dry:
            resp = self.client.place_market_order(self.account_id, self.contract_id, side_code, size, self._tag("entry"))
            entry_order_id = resp.get("orderId")
            pos = self._wait_for_position()
            if pos is None:
                log.error("Entry order %s did not produce a visible position; not placing brackets.", entry_order_id)
                self.journal.write("ERROR", mode=self.mode, strategy=sig.strategy, reason="entry not filled/visible")
                self.counters.record(sig.strategy)
                self._save_state()
                return
            entry_price = float(pos.get("averagePrice") or sig.entry)
            size = abs(int(pos.get("size") or size))

        # Keep the planned stop/target distances from the actual fill.
        stop_dist = abs(sig.entry - sig.stop)
        tgt_dist = abs(sig.target - sig.entry)
        if sig.side == LONG:
            stop, target = entry_price - stop_dist, entry_price + tgt_dist
        else:
            stop, target = entry_price + stop_dist, entry_price - tgt_dist
        stop, target = round_to_tick(stop), round_to_tick(target)

        self.trade = OpenTrade(sig.strategy, sig.side, size, entry_price, stop, target, now,
                               entry_order_id=entry_order_id)
        self.counters.record(sig.strategy)

        if not dry:
            self._place_protection()
        if self.trade is not None:
            self.journal.write("DRY_RUN_ENTRY" if dry else "ENTRY", now, mode=self.mode,
                               strategy=sig.strategy, side=sig.side, contracts=size, price=entry_price,
                               stop=stop, target=target, account=self.account.get("name"),
                               contract=self.contract_id, order_id=entry_order_id, reason=sig.reason)
        self._save_state()

    def _wait_for_position(self, attempts: int = 10, delay: float = 0.5) -> dict | None:
        for _ in range(attempts):
            pos = self.broker_position()
            if pos is not None:
                return pos
            self.sleep(delay)
        return None

    def _place_protection(self) -> None:
        t = self.trade
        exit_side = self._exit_side(t.side)
        try:
            r = self.client.place_stop_order(self.account_id, self.contract_id, exit_side, t.size, t.stop,
                                             self._tag("sl"))
            t.stop_order_id = r.get("orderId")
        except ProjectXError as exc:
            log.error("Failed to place stop order: %s. Flattening for safety.", exc)
            self.flatten("stop order could not be placed")
            return
        try:
            r = self.client.place_limit_order(self.account_id, self.contract_id, exit_side, t.size, t.target,
                                              self._tag("tp"))
            t.target_order_id = r.get("orderId")
        except ProjectXError as exc:
            log.error("Failed to place target order: %s. Stop is in place; continuing.", exc)

    def cancel_contract_orders(self) -> int:
        if self.cfg.secrets.dry_run:
            return 0
        n = 0
        for o in self.client.search_open_orders(self.account_id):
            if o.get("contractId") == self.contract_id:
                try:
                    self.client.cancel_order(self.account_id, int(o["id"]))
                    n += 1
                except ProjectXError as exc:
                    log.warning("Cancel order %s failed: %s", o.get("id"), exc)
        return n

    def flatten(self, reason: str) -> None:
        now = self.clock()
        log.warning("FLATTEN: %s", reason)
        if not self.cfg.secrets.dry_run:
            try:
                self.cancel_contract_orders()
            except ProjectXError as exc:
                log.error("Cancel working orders failed: %s", exc)
            try:
                self.client.close_contract(self.account_id, self.contract_id)
            except ProjectXError as exc:
                log.error("closeContract failed: %s", exc)
        if self.trade is not None:
            self._record_exit(self.last_price if self.last_price is not None else self.trade.entry,
                              f"flatten: {reason}")
        self.journal.write("FLATTEN", now, mode=self.mode, reason=reason, account=self.account.get("name"),
                           contract=self.contract_id)

    def _record_exit(self, exit_price: float, reason: str) -> None:
        t = self.trade
        if t is None:
            return
        dry = self.cfg.secrets.dry_run
        pts = (exit_price - t.entry) if t.side == LONG else (t.entry - exit_price)
        pnl = round(pts * MNQ_POINT_VALUE * t.size, 2)
        if dry:
            self.sim_realized = round(self.sim_realized + pnl, 2)
        self.journal.write("DRY_RUN_EXIT" if dry else "EXIT", self.clock(), mode=self.mode,
                           strategy=t.strategy, side=t.side, contracts=t.size, price=exit_price,
                           stop=t.stop, target=t.target, pnl_usd=pnl,
                           account=self.account.get("name"), contract=self.contract_id, reason=reason)
        log.info("EXIT %s %s @ %s (%s) P&L ~$%.2f", t.strategy, t.side, exit_price, reason, pnl)
        self.trade = None
        self._save_state()

    # ------------------------------------------------------------- management
    def manage_dry_run_trade(self) -> None:
        """Simulate stop/target fills using bars that closed after the entry."""
        t = self.trade
        if t is None:
            return
        mins = self.cfg.runtime.bar_minutes
        for b in self.bars:
            if b.end(mins) <= t.opened_at:
                continue
            if t.side == LONG:
                if b.low <= t.stop:
                    self._record_exit(min(b.open, t.stop), "stop loss (simulated)")
                    return
                if b.high >= t.target:
                    self._record_exit(t.target, "take profit (simulated)")
                    return
            else:
                if b.high >= t.stop:
                    self._record_exit(max(b.open, t.stop), "stop loss (simulated)")
                    return
                if b.low <= t.target:
                    self._record_exit(t.target, "take profit (simulated)")
                    return

    def manage_live_trade(self) -> None:
        t = self.trade
        pos = self.broker_position()
        if pos is None:
            if t is not None:
                self.cancel_contract_orders()
                self._record_exit(self._infer_exit_price(t), "position closed (stop/target/manual)")
            return
        if t is None:
            log.warning("An open %s position exists that the bot is not tracking; no new entries will be made.",
                        self.contract_id)
            return
        if self.last_price is not None:
            breached = (self.last_price <= t.stop) if t.side == LONG else (self.last_price >= t.stop)
            if breached:
                self.flatten(f"price {self.last_price} through stop {t.stop}")
                return
        try:
            open_ids = {int(o["id"]) for o in self.client.search_open_orders(self.account_id)
                        if o.get("contractId") == self.contract_id}
        except ProjectXError as exc:
            log.warning("Could not read open orders: %s", exc)
            return
        if t.stop_order_id is not None and int(t.stop_order_id) not in open_ids:
            t.missing_stop_checks += 1
            if t.missing_stop_checks >= 2:
                log.error("Protective stop order missing while in position; flattening.")
                self.flatten("protective stop missing")
        else:
            t.missing_stop_checks = 0

    def _infer_exit_price(self, t: OpenTrade) -> float:
        fallback = self.last_price if self.last_price is not None else t.entry
        try:
            orders = self.client.search_orders(self.account_id, t.opened_at - timedelta(minutes=1), self.clock())
        except ProjectXError:
            return fallback
        filled = [o for o in orders if o.get("contractId") == self.contract_id and o.get("status") == 2
                  and o.get("id") != t.entry_order_id and o.get("filledPrice") is not None]
        for oid in (t.stop_order_id, t.target_order_id):
            for o in filled:
                if oid is not None and o.get("id") == oid:
                    return float(o["filledPrice"])
        if filled:
            filled.sort(key=lambda o: o.get("updateTimestamp") or "")
            return float(filled[-1]["filledPrice"])
        return fallback

    # ------------------------------------------------------------- cycle
    def risk_check(self) -> None:
        now = self.clock()
        today = now.astimezone(CT).date()
        if self.risk.day != today:
            self.risk.roll_day(now)
            self.counters.roll(today)
            self.sim_realized = 0.0
            self.flattened_today = False
            self._restore_state()
        pnl = self.daily_pnl()
        reason = self.risk.should_flatten(now, pnl)
        if not reason:
            return
        time_flatten = self.risk.past_flatten_time(now)
        in_pos = self.trade is not None or self.position_open()
        if time_flatten:
            if in_pos or not self.flattened_today:
                if in_pos or not self.cfg.secrets.dry_run:
                    self.flatten(reason)
                self.flattened_today = True
                self._save_state()
            return
        if in_pos:
            self.flatten(reason)
        if not self.risk.locked:
            self.risk.lock(reason)
            self.journal.write("LOCKOUT", now, mode=self.mode, daily_pnl_usd=pnl, reason=reason)
            log.warning("Locked out for the day: %s", reason)
            self._save_state()

    def on_bar_close(self) -> None:
        now = self.clock()
        bars = self.fetch_bars()
        if not bars:
            log.info("No closed bars returned.")
            return
        last = bars[-1]
        if self.last_bar_start is not None and last.start <= self.last_bar_start:
            return
        self.last_bar_start = last.start

        if self.cfg.secrets.dry_run:
            self.manage_dry_run_trade()

        in_pos = self.trade is not None or self.position_open()
        signal, notes = self.coordinator.evaluate(bars, self.counters, in_pos)
        close_ct = last.end(self.cfg.runtime.bar_minutes).astimezone(CT)
        log.info("Bar closing %s CT, close %.2f | %s", close_ct.strftime("%H:%M"), last.close,
                 "; ".join(notes) or "evaluated")
        if signal is None:
            return
        pnl = self.daily_pnl()
        decision = self.risk.can_open_trade(now, self.counters.total_trades, pnl, in_pos)
        if not decision.allowed:
            log.info("Signal %s %s skipped: %s", signal.strategy, signal.side, decision.reason)
            self.journal.write("SKIP", now, mode=self.mode, strategy=signal.strategy, side=signal.side,
                               price=signal.entry, daily_pnl_usd=pnl, reason=decision.reason)
            return
        self.enter(signal)

    def manage_position(self) -> None:
        # Dry-run exits are simulated on closed bars inside on_bar_close.
        if self.cfg.secrets.dry_run:
            return
        self.manage_live_trade()

    # ------------------------------------------------------------- loop
    def run(self) -> None:
        self.setup()
        log.info("Bot running in %s mode. Press Ctrl+C to stop.", self.mode)
        self.fetch_bars()
        minutes = self.cfg.runtime.bar_minutes
        next_eval = 0.0
        try:
            while not self._stop:
                try:
                    self.client.refresh_if_old()
                    self.risk_check()
                    self.manage_position()
                    now = self.clock()
                    epoch = now.timestamp()
                    step = minutes * 60
                    boundary = int(epoch // step) * step
                    if epoch >= boundary + self.cfg.runtime.bar_close_delay_seconds and next_eval <= boundary:
                        self.on_bar_close()
                        next_eval = boundary + 1
                except ProjectXError as exc:
                    log.error("API error in loop: %s", exc)
                wait = seconds_until_next_check(self.clock(), minutes, self.cfg.runtime.bar_close_delay_seconds,
                                                self.cfg.runtime.poll_seconds)
                self.sleep(wait)
        except KeyboardInterrupt:
            self.shutdown()

    def shutdown(self) -> None:
        log.info("Shutdown requested.")
        in_pos = self.trade is not None
        try:
            in_pos = in_pos or self.position_open()
        except ProjectXError:
            pass
        if in_pos:
            answer = ""
            if sys.stdin and sys.stdin.isatty():
                try:
                    answer = input("A position is open. Flatten it and cancel working orders? [y/N]: ").strip().lower()
                except EOFError:
                    answer = ""
            if answer == "y":
                self.flatten("user shutdown")
            else:
                log.warning("Leaving the open position as is. Check the protective orders on TopstepX.")
        self._save_state()
        log.info("Bye.")


# --------------------------------------------------------------------------- check
def run_check(cfg: BotConfig) -> int:
    client = ProjectXClient(cfg.secrets.username, cfg.secrets.api_key, cfg.api.base_url,
                            dry_run=True, timeout=cfg.api.timeout_seconds, max_retries=cfg.api.max_retries)
    print(f"API base URL: {cfg.api.base_url}")
    print(f"DRY_RUN in .env: {cfg.secrets.dry_run}")
    try:
        client.authenticate()
        print("Login: OK")
        accounts = client.search_accounts(only_active=True)
        print(f"Active accounts ({len(accounts)}):")
        for a in accounts:
            flag = check_account_allowed(a, cfg.risk)
            print(f"  id={a.get('id')}  name={a.get('name')}  balance={a.get('balance')}  "
                  f"canTrade={a.get('canTrade')}  simulated={a.get('simulated')}  "
                  f"practice_ok={'yes' if flag.allowed else 'no'}")
        try:
            acct = select_account(accounts, cfg.secrets.account_id, cfg.secrets.account_name, cfg.risk)
            print(f"Selected account: {acct.get('name')} (id {acct.get('id')})")
        except ValueError as exc:
            print(f"Account selection: {exc}")
        c = client.find_active_contract(cfg.symbol, live=cfg.api.use_live_data)
        print(f"Active {cfg.symbol} contract: {c.get('id')} ({c.get('name')}), tickSize={c.get('tickSize')}, "
              f"tickValue={c.get('tickValue')}")
        now = datetime.now(CT)
        raw = client.retrieve_bars(c["id"], now - timedelta(days=cfg.api.history_lookback_days), now,
                                   unit=UNIT_MINUTE, unit_number=cfg.runtime.bar_minutes, limit=500,
                                   live=cfg.api.use_live_data, include_partial_bar=False)
        bars = bars_from_api(raw, now, cfg.runtime.bar_minutes)
        if bars:
            lb = bars[-1]
            print(f"5-min bars received: {len(bars)}; latest closed bar opened "
                  f"{lb.start.astimezone(CT):%Y-%m-%d %H:%M} CT, close {lb.close}")
        else:
            print("No bars returned (market may be closed, or data subscription issue).")
        print("Check complete. No orders were placed.")
        return 0
    except ProjectXError as exc:
        print(f"Check failed: {exc}")
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TopstepX MNQ trading bot (local)")
    parser.add_argument("--check", action="store_true",
                        help="verify credentials, list accounts, resolve MNQ; no trades")
    parser.add_argument("--config", default="config.yaml", help="path to config.yaml")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(yaml_file=args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    setup_logging(cfg.log_path)

    if args.check:
        return run_check(cfg)

    client = ProjectXClient(cfg.secrets.username, cfg.secrets.api_key, cfg.api.base_url,
                            dry_run=cfg.secrets.dry_run, timeout=cfg.api.timeout_seconds,
                            max_retries=cfg.api.max_retries)
    journal = TradeJournal(cfg.log_path)
    bot = TradingBot(cfg, client, journal)
    try:
        bot.run()
    except SystemExit as exc:
        log.error(str(exc))
        return 3
    except ProjectXError as exc:
        log.error("Fatal API error: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
