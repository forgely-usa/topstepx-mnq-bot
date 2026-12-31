"""Risk guardrails for a Topstep 150K account.

Defaults: 2 MNQ (hard cap 3), $500 daily loss lockout, optional $1,200 daily profit
lockout, 3 trades/day, flatten at 15:00 CT (Topstep weekday cutoff is 15:10 CT), and a
Practice-account safety lock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from .config import RiskConfig
from .indicators import CT, MNQ_POINT_VALUE


@dataclass
class RiskDecision:
    allowed: bool
    reason: str = ""


def is_practice_account(account: dict, patterns: list[str]) -> bool:
    name = str(account.get("name", "") or "").upper()
    return any(p.upper() in name for p in patterns if p)


def check_account_allowed(account: dict, cfg: RiskConfig) -> RiskDecision:
    """Practice-account safety lock plus basic tradability checks."""
    if not account:
        return RiskDecision(False, "no account selected")
    if account.get("canTrade") is False:
        return RiskDecision(False, f"account {account.get('name')} is not allowed to trade (canTrade=false)")
    if account.get("simulated") is False:
        return RiskDecision(False, f"account {account.get('name')} is not a simulated account")
    if cfg.require_practice_account and not is_practice_account(account, cfg.practice_name_patterns):
        return RiskDecision(
            False,
            f"account '{account.get('name')}' does not look like a Practice account "
            f"(name must contain one of {cfg.practice_name_patterns}). "
            "Set risk.require_practice_account: false only if you really intend to trade it.",
        )
    return RiskDecision(True, "account ok")


def select_account(accounts: list[dict], account_id: int | None, account_name: str, cfg: RiskConfig) -> dict:
    """Pick the trading account.

    Priority: explicit id -> explicit name substring -> the single Practice account.
    Raises ValueError with a helpful message if the choice is ambiguous or missing.
    """
    if not accounts:
        raise ValueError("No active accounts returned by /api/Account/search")
    if account_id is not None:
        for a in accounts:
            if int(a.get("id")) == int(account_id):
                return a
        raise ValueError(f"Account id {account_id} not found among active accounts")
    if account_name:
        hits = [a for a in accounts if account_name.upper() in str(a.get("name", "")).upper()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise ValueError(f"No account name contains '{account_name}'")
        raise ValueError(f"Several accounts match '{account_name}': {[a.get('name') for a in hits]}")
    practice = [a for a in accounts if is_practice_account(a, cfg.practice_name_patterns)]
    if len(practice) == 1:
        return practice[0]
    if len(practice) > 1:
        raise ValueError(
            "More than one Practice account found; set TOPSTEPX_ACCOUNT_ID in .env. "
            f"Candidates: {[(a.get('id'), a.get('name')) for a in practice]}"
        )
    if len(accounts) == 1 and not cfg.require_practice_account:
        return accounts[0]
    raise ValueError(
        "Could not find a Practice account automatically. Run --check to list accounts and set "
        "TOPSTEPX_ACCOUNT_ID in .env."
    )


def clamp_contracts(requested: int, cfg: RiskConfig) -> int:
    return max(1, min(int(requested), int(cfg.max_contracts)))


def unrealized_pnl_usd(side: str, entry: float, last: float, size: int, point_value: float = MNQ_POINT_VALUE) -> float:
    pts = (last - entry) if side == "LONG" else (entry - last)
    return pts * point_value * size


def realized_pnl_from_trades(trades: list[dict], contract_id: str | None = None) -> float:
    """Net realized P&L from /api/Trade/search rows.

    Docs: profitAndLoss is null on a half-turn (opening) fill; closing fills carry the
    realized P&L. Fees and commissions are subtracted. Voided trades are ignored.
    """
    total = 0.0
    for t in trades:
        if t.get("voided"):
            continue
        if contract_id and t.get("contractId") != contract_id:
            continue
        pnl = t.get("profitAndLoss")
        if pnl is not None:
            total += float(pnl)
        total -= float(t.get("fees") or 0.0)
        total -= float(t.get("commissions") or 0.0)
    return round(total, 2)


class RiskManager:
    def __init__(self, cfg: RiskConfig):
        self.cfg = cfg
        self.locked = False
        self.lock_reason = ""
        self.day = None

    # ------------------------------------------------------------- day handling
    def roll_day(self, now_ct: datetime) -> bool:
        d = now_ct.astimezone(CT).date()
        if self.day != d:
            self.day = d
            self.locked = False
            self.lock_reason = ""
            return True
        return False

    def lock(self, reason: str) -> None:
        self.locked = True
        self.lock_reason = reason

    # ------------------------------------------------------------- checks
    def past_flatten_time(self, now_ct: datetime) -> bool:
        t = now_ct.astimezone(CT).time()
        # Flatten window: from flatten_time until the 17:00 CT Globex reopen.
        return self.cfg.flatten_time_ct <= t < time(17, 0)

    def should_flatten(self, now_ct: datetime, daily_pnl: float) -> str | None:
        """Return a reason if everything must be flattened now, else None."""
        if self.past_flatten_time(now_ct):
            return f"flatten time {self.cfg.flatten_time_ct:%H:%M} CT reached"
        if daily_pnl <= -abs(self.cfg.daily_max_loss_usd):
            return f"daily loss limit hit (P&L {daily_pnl:.2f} <= -{self.cfg.daily_max_loss_usd:.2f})"
        pt = self.cfg.daily_profit_target_usd
        if pt is not None and daily_pnl >= pt:
            return f"daily profit target reached (P&L {daily_pnl:.2f} >= {pt:.2f})"
        return None

    def can_open_trade(self, now_ct: datetime, trades_today: int, daily_pnl: float, position_open: bool) -> RiskDecision:
        now_ct = now_ct.astimezone(CT)
        if self.locked:
            return RiskDecision(False, f"locked for the day: {self.lock_reason}")
        if position_open:
            return RiskDecision(False, "a position is already open")
        if now_ct.weekday() >= 5:
            return RiskDecision(False, "weekend")
        if self.past_flatten_time(now_ct):
            return RiskDecision(False, "past flatten time")
        if now_ct.time() >= self.cfg.no_new_entries_after_ct:
            return RiskDecision(False, f"no new entries after {self.cfg.no_new_entries_after_ct:%H:%M} CT")
        if trades_today >= self.cfg.max_trades_per_day:
            return RiskDecision(False, f"max trades per day reached ({trades_today}/{self.cfg.max_trades_per_day})")
        if daily_pnl <= -abs(self.cfg.daily_max_loss_usd):
            return RiskDecision(False, "daily loss limit reached")
        pt = self.cfg.daily_profit_target_usd
        if pt is not None and daily_pnl >= pt:
            return RiskDecision(False, "daily profit target reached")
        return RiskDecision(True, "ok")

    def contracts_for_trade(self) -> int:
        return clamp_contracts(self.cfg.contracts, self.cfg)
