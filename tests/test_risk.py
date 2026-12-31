
import pytest

from bot.config import ConfigError, RiskConfig, load_config
from bot.risk import (
    RiskManager,
    check_account_allowed,
    clamp_contracts,
    is_practice_account,
    realized_pnl_from_trades,
    select_account,
    unrealized_pnl_usd,
)
from conftest import ct


def test_defaults_for_150k():
    cfg = RiskConfig()
    assert cfg.contracts == 2
    assert cfg.max_contracts == 3
    assert cfg.daily_max_loss_usd == 500
    assert cfg.daily_profit_target_usd == 1200
    assert cfg.max_trades_per_day == 3
    assert cfg.flatten_time_ct.hour == 15 and cfg.flatten_time_ct.minute == 0
    assert cfg.require_practice_account is True


def test_contract_cap():
    cfg = RiskConfig()
    assert clamp_contracts(5, cfg) == 3
    assert clamp_contracts(2, cfg) == 2
    assert RiskManager(cfg).contracts_for_trade() == 2


def test_daily_loss_lockout():
    rm = RiskManager(RiskConfig())
    now = ct(2026, 12, 28, 10, 0)
    rm.roll_day(now)
    assert rm.should_flatten(now, -499.99) is None
    reason = rm.should_flatten(now, -500.0)
    assert reason and "loss" in reason
    rm.lock(reason)
    d = rm.can_open_trade(now, 0, -500.0, False)
    assert not d.allowed and "locked" in d.reason
    # next day unlocks
    rm.roll_day(ct(2026, 12, 29, 8, 0))
    assert not rm.locked


def test_profit_target_lockout():
    rm = RiskManager(RiskConfig())
    now = ct(2026, 12, 28, 10, 0)
    assert rm.should_flatten(now, 1199) is None
    assert "profit" in rm.should_flatten(now, 1200)
    rm2 = RiskManager(RiskConfig(daily_profit_target_usd=None))
    assert rm2.should_flatten(now, 5000) is None


def test_max_trades_per_day():
    rm = RiskManager(RiskConfig())
    now = ct(2026, 12, 28, 10, 0)
    assert rm.can_open_trade(now, 2, 0, False).allowed
    d = rm.can_open_trade(now, 3, 0, False)
    assert not d.allowed and "max trades" in d.reason


def test_single_position():
    rm = RiskManager(RiskConfig())
    assert not rm.can_open_trade(ct(2026, 12, 28, 10, 0), 0, 0, True).allowed


def test_flatten_at_1500_ct():
    rm = RiskManager(RiskConfig())
    assert not rm.past_flatten_time(ct(2026, 12, 28, 14, 59))
    assert rm.past_flatten_time(ct(2026, 12, 28, 15, 0))
    assert rm.past_flatten_time(ct(2026, 12, 28, 15, 9))
    assert "flatten" in rm.should_flatten(ct(2026, 12, 28, 15, 0), 0)
    assert not rm.can_open_trade(ct(2026, 12, 28, 15, 0), 0, 0, False).allowed
    # evening Globex session is not inside the flatten window
    assert not rm.past_flatten_time(ct(2026, 12, 28, 18, 0))


def test_no_new_entries_late():
    rm = RiskManager(RiskConfig())
    assert not rm.can_open_trade(ct(2026, 12, 28, 14, 50), 0, 0, False).allowed


def test_practice_account_lock():
    cfg = RiskConfig()
    assert is_practice_account({"name": "PRAC-V2-12345-678"}, cfg.practice_name_patterns)
    assert is_practice_account({"name": "Practice"}, cfg.practice_name_patterns)
    assert check_account_allowed({"name": "PRAC-V2-1", "canTrade": True, "simulated": True}, cfg).allowed
    d = check_account_allowed({"name": "50KTC-V2-1", "canTrade": True, "simulated": True}, cfg)
    assert not d.allowed and "Practice" in d.reason
    d = check_account_allowed({"name": "EXPRESS-V2-1", "canTrade": True}, cfg)
    assert not d.allowed
    # disabled lock allows other simulated accounts
    assert check_account_allowed({"name": "50KTC-V2-1", "simulated": True}, RiskConfig(require_practice_account=False)).allowed
    # non-simulated always refused
    assert not check_account_allowed({"name": "PRAC-1", "simulated": False}, cfg).allowed
    assert not check_account_allowed({"name": "PRAC-1", "canTrade": False}, cfg).allowed


def test_select_account():
    cfg = RiskConfig()
    accts = [{"id": 1, "name": "50KTC-V2-1"}, {"id": 2, "name": "PRAC-V2-2"}]
    assert select_account(accts, None, "", cfg)["id"] == 2
    assert select_account(accts, 1, "", cfg)["id"] == 1
    assert select_account(accts, None, "prac", cfg)["id"] == 2
    with pytest.raises(ValueError):
        select_account([{"id": 1, "name": "50KTC"}], None, "", cfg)


def test_pnl_helpers():
    assert unrealized_pnl_usd("LONG", 20000, 20010, 2) == 40.0
    assert unrealized_pnl_usd("SHORT", 20000, 20010, 2) == -40.0
    trades = [
        {"contractId": "C", "profitAndLoss": None, "fees": 0.5, "commissions": 0.1},
        {"contractId": "C", "profitAndLoss": 100.0, "fees": 0.5, "commissions": 0.1},
        {"contractId": "C", "profitAndLoss": 999.0, "voided": True},
        {"contractId": "OTHER", "profitAndLoss": 50.0},
    ]
    assert realized_pnl_from_trades(trades, "C") == pytest.approx(98.8)


def test_load_config_defaults(tmp_path):
    cfg = load_config(root=tmp_path, environ={})
    assert cfg.secrets.dry_run is True
    assert cfg.orb.enabled and cfg.pullback.enabled
    assert cfg.risk.contracts == 2


def test_config_rejects_contracts_above_cap(tmp_path):
    (tmp_path / "config.yaml").write_text("risk:\n  contracts: 4\n  max_contracts: 3\n")
    with pytest.raises(ConfigError):
        load_config(root=tmp_path, environ={})


def test_config_rejects_late_flatten(tmp_path):
    (tmp_path / "config.yaml").write_text("risk:\n  flatten_time_ct: '15:15'\n")
    with pytest.raises(ConfigError):
        load_config(root=tmp_path, environ={})
