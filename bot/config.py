"""Configuration loading: .env (secrets) + config.yaml (strategy / risk settings)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_BASE_URL = "https://api.topstepx.com"


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


def parse_hhmm(value: Any, name: str) -> time:
    if isinstance(value, time):
        return value
    try:
        hh, mm = str(value).strip().split(":")[:2]
        return time(int(hh), int(mm))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"{name}: expected HH:MM time, got {value!r}") from exc


def parse_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in {"1", "true", "yes", "y", "on"}:
        return True
    if s in {"0", "false", "no", "n", "off", ""}:
        return False
    raise ConfigError(f"Invalid boolean value: {value!r}")


@dataclass
class OrbConfig:
    enabled: bool = True
    range_start_ct: time = time(8, 30)
    range_end_ct: time = time(8, 45)
    entry_start_ct: time = time(8, 45)
    entry_end_ct: time = time(10, 30)
    min_range_points: float = 15.0
    max_range_points: float = 120.0
    max_stop_points: float = 45.0
    reward_risk: float = 2.0
    max_trades_per_day: int = 1


@dataclass
class PullbackConfig:
    enabled: bool = True
    ema_fast: int = 9
    ema_slow: int = 21
    atr_period: int = 14
    entry_start_ct: time = time(8, 50)
    entry_end_ct: time = time(11, 30)
    afternoon_enabled: bool = False
    afternoon_start_ct: time = time(12, 30)
    afternoon_end_ct: time = time(14, 30)
    atr_stop_mult: float = 1.5
    min_stop_points: float = 15.0
    max_stop_points: float = 40.0
    reward_risk: float = 1.8
    max_trades_per_day: int = 2
    zone_tolerance_points: float = 0.0


@dataclass
class RiskConfig:
    contracts: int = 2
    max_contracts: int = 3
    daily_max_loss_usd: float = 500.0
    daily_profit_target_usd: float | None = 1200.0
    max_trades_per_day: int = 3
    flatten_time_ct: time = time(15, 0)
    require_practice_account: bool = True
    practice_name_patterns: list[str] = field(default_factory=lambda: ["PRAC", "PRACTICE"])
    no_new_entries_after_ct: time = time(14, 45)


@dataclass
class ApiConfig:
    base_url: str = DEFAULT_BASE_URL
    timeout_seconds: float = 15.0
    max_retries: int = 3
    use_live_data: bool = False  # 'live' flag on contract/bar requests; sim accounts use false
    history_lookback_days: int = 4


@dataclass
class RuntimeConfig:
    poll_seconds: float = 10.0
    bar_close_delay_seconds: float = 8.0
    bar_minutes: int = 5
    log_dir: str = "logs"


@dataclass
class Secrets:
    username: str = ""
    api_key: str = ""
    account_id: int | None = None
    account_name: str = ""
    dry_run: bool = True


@dataclass
class BotConfig:
    secrets: Secrets
    orb: OrbConfig
    pullback: PullbackConfig
    risk: RiskConfig
    api: ApiConfig
    runtime: RuntimeConfig
    symbol: str = "MNQ"
    root: Path = PROJECT_ROOT

    @property
    def log_path(self) -> Path:
        p = Path(self.runtime.log_dir)
        return p if p.is_absolute() else self.root / p


def _get(d: dict, key: str, default: Any) -> Any:
    v = d.get(key, default)
    return default if v is None and default is not None else v


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return data


def load_config(
    root: Path | str | None = None,
    env_file: str = ".env",
    yaml_file: str = "config.yaml",
    environ: dict | None = None,
) -> BotConfig:
    root = Path(root) if root else PROJECT_ROOT
    env_path = root / env_file
    if env_path.exists():
        load_dotenv(env_path, override=False)
    env = environ if environ is not None else os.environ
    raw = _load_yaml(root / yaml_file)

    acct_raw = str(env.get("TOPSTEPX_ACCOUNT_ID", "") or "").strip()
    account_id = None
    if acct_raw:
        try:
            account_id = int(acct_raw)
        except ValueError as exc:
            raise ConfigError("TOPSTEPX_ACCOUNT_ID must be a number (the account 'id')") from exc

    secrets = Secrets(
        username=str(env.get("TOPSTEPX_USERNAME", "") or "").strip(),
        api_key=str(env.get("TOPSTEPX_API_KEY", "") or "").strip(),
        account_id=account_id,
        account_name=str(env.get("TOPSTEPX_ACCOUNT_NAME", "") or "").strip(),
        dry_run=parse_bool(env.get("DRY_RUN"), True),
    )

    o = raw.get("orb", {}) or {}
    orb = OrbConfig(
        enabled=parse_bool(o.get("enabled"), True),
        range_start_ct=parse_hhmm(_get(o, "range_start_ct", "08:30"), "orb.range_start_ct"),
        range_end_ct=parse_hhmm(_get(o, "range_end_ct", "08:45"), "orb.range_end_ct"),
        entry_start_ct=parse_hhmm(_get(o, "entry_start_ct", "08:45"), "orb.entry_start_ct"),
        entry_end_ct=parse_hhmm(_get(o, "entry_end_ct", "10:30"), "orb.entry_end_ct"),
        min_range_points=float(_get(o, "min_range_points", 15.0)),
        max_range_points=float(_get(o, "max_range_points", 120.0)),
        max_stop_points=float(_get(o, "max_stop_points", 45.0)),
        reward_risk=float(_get(o, "reward_risk", 2.0)),
        max_trades_per_day=int(_get(o, "max_trades_per_day", 1)),
    )

    p = raw.get("pullback", {}) or {}
    pullback = PullbackConfig(
        enabled=parse_bool(p.get("enabled"), True),
        ema_fast=int(_get(p, "ema_fast", 9)),
        ema_slow=int(_get(p, "ema_slow", 21)),
        atr_period=int(_get(p, "atr_period", 14)),
        entry_start_ct=parse_hhmm(_get(p, "entry_start_ct", "08:50"), "pullback.entry_start_ct"),
        entry_end_ct=parse_hhmm(_get(p, "entry_end_ct", "11:30"), "pullback.entry_end_ct"),
        afternoon_enabled=parse_bool(p.get("afternoon_enabled"), False),
        afternoon_start_ct=parse_hhmm(_get(p, "afternoon_start_ct", "12:30"), "pullback.afternoon_start_ct"),
        afternoon_end_ct=parse_hhmm(_get(p, "afternoon_end_ct", "14:30"), "pullback.afternoon_end_ct"),
        atr_stop_mult=float(_get(p, "atr_stop_mult", 1.5)),
        min_stop_points=float(_get(p, "min_stop_points", 15.0)),
        max_stop_points=float(_get(p, "max_stop_points", 40.0)),
        reward_risk=float(_get(p, "reward_risk", 1.8)),
        max_trades_per_day=int(_get(p, "max_trades_per_day", 2)),
        zone_tolerance_points=float(_get(p, "zone_tolerance_points", 0.0)),
    )

    r = raw.get("risk", {}) or {}
    pt = r.get("daily_profit_target_usd", 1200.0)
    risk = RiskConfig(
        contracts=int(_get(r, "contracts", 2)),
        max_contracts=int(_get(r, "max_contracts", 3)),
        daily_max_loss_usd=float(_get(r, "daily_max_loss_usd", 500.0)),
        daily_profit_target_usd=None if pt in (None, 0, "0", False) else float(pt),
        max_trades_per_day=int(_get(r, "max_trades_per_day", 3)),
        flatten_time_ct=parse_hhmm(_get(r, "flatten_time_ct", "15:00"), "risk.flatten_time_ct"),
        require_practice_account=parse_bool(r.get("require_practice_account"), True),
        practice_name_patterns=[str(x).upper() for x in _get(r, "practice_name_patterns", ["PRAC", "PRACTICE"])],
        no_new_entries_after_ct=parse_hhmm(_get(r, "no_new_entries_after_ct", "14:45"), "risk.no_new_entries_after_ct"),
    )

    a = raw.get("api", {}) or {}
    api = ApiConfig(
        base_url=str(_get(a, "base_url", DEFAULT_BASE_URL)).rstrip("/"),
        timeout_seconds=float(_get(a, "timeout_seconds", 15.0)),
        max_retries=int(_get(a, "max_retries", 3)),
        use_live_data=parse_bool(a.get("use_live_data"), False),
        history_lookback_days=int(_get(a, "history_lookback_days", 4)),
    )

    rt = raw.get("runtime", {}) or {}
    runtime = RuntimeConfig(
        poll_seconds=float(_get(rt, "poll_seconds", 10.0)),
        bar_close_delay_seconds=float(_get(rt, "bar_close_delay_seconds", 8.0)),
        bar_minutes=int(_get(rt, "bar_minutes", 5)),
        log_dir=str(_get(rt, "log_dir", "logs")),
    )

    cfg = BotConfig(
        secrets=secrets,
        orb=orb,
        pullback=pullback,
        risk=risk,
        api=api,
        runtime=runtime,
        symbol=str(_get(raw, "symbol", "MNQ")).upper(),
        root=root,
    )
    validate_config(cfg)
    return cfg


def validate_config(cfg: BotConfig) -> None:
    r = cfg.risk
    if r.max_contracts < 1:
        raise ConfigError("risk.max_contracts must be >= 1")
    if r.contracts < 1:
        raise ConfigError("risk.contracts must be >= 1")
    if r.contracts > r.max_contracts:
        raise ConfigError(
            f"risk.contracts ({r.contracts}) exceeds risk.max_contracts ({r.max_contracts})"
        )
    if r.daily_max_loss_usd <= 0:
        raise ConfigError("risk.daily_max_loss_usd must be > 0")
    if r.daily_profit_target_usd is not None and r.daily_profit_target_usd <= 0:
        raise ConfigError("risk.daily_profit_target_usd must be > 0 or empty to disable")
    if r.max_trades_per_day < 1:
        raise ConfigError("risk.max_trades_per_day must be >= 1")
    if r.flatten_time_ct > time(15, 10):
        raise ConfigError("risk.flatten_time_ct must be at or before 15:10 CT (Topstep cutoff is 15:10)")
    if not r.practice_name_patterns:
        raise ConfigError("risk.practice_name_patterns cannot be empty")

    o = cfg.orb
    if not (o.range_start_ct < o.range_end_ct <= o.entry_end_ct):
        raise ConfigError("orb: need range_start_ct < range_end_ct <= entry_end_ct")
    if o.entry_start_ct < o.range_end_ct:
        raise ConfigError("orb.entry_start_ct must be at or after orb.range_end_ct")
    if o.min_range_points < 0 or o.max_range_points <= o.min_range_points:
        raise ConfigError("orb: need 0 <= min_range_points < max_range_points")
    if o.max_stop_points <= 0 or o.reward_risk <= 0:
        raise ConfigError("orb: max_stop_points and reward_risk must be > 0")

    p = cfg.pullback
    if p.ema_fast >= p.ema_slow:
        raise ConfigError("pullback.ema_fast must be smaller than pullback.ema_slow")
    if p.min_stop_points <= 0 or p.max_stop_points < p.min_stop_points:
        raise ConfigError("pullback: need 0 < min_stop_points <= max_stop_points")
    if p.atr_stop_mult <= 0 or p.reward_risk <= 0:
        raise ConfigError("pullback: atr_stop_mult and reward_risk must be > 0")
    if cfg.runtime.bar_minutes <= 0 or cfg.runtime.poll_seconds <= 0:
        raise ConfigError("runtime: bar_minutes and poll_seconds must be > 0")
    if not (cfg.orb.enabled or cfg.pullback.enabled):
        raise ConfigError("Enable at least one strategy (orb.enabled or pullback.enabled)")
