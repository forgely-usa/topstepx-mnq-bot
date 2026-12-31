"""Trade journal (logs/trades.csv) and logging setup (console + logs/bot.log)."""

from __future__ import annotations

import csv
import json
import logging
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .indicators import CT

CSV_FIELDS = [
    "timestamp_ct",
    "event",        # SIGNAL, ENTRY, EXIT, FLATTEN, LOCKOUT, SKIP, ERROR, DRY_RUN_ENTRY...
    "mode",         # DRY_RUN or LIVE_SIM_ACCOUNT
    "strategy",
    "side",
    "contracts",
    "price",
    "stop",
    "target",
    "pnl_usd",
    "daily_pnl_usd",
    "account",
    "contract",
    "order_id",
    "reason",
]


def setup_logging(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("bot")
    logger.setLevel(level)
    if logger.handlers:
        return logger
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    fh = RotatingFileHandler(log_dir / "bot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(ch)
    logger.addHandler(fh)
    return logger


class TradeJournal:
    def __init__(self, log_dir: Path):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.csv_path = self.log_dir / "trades.csv"
        self.state_path = self.log_dir / "state.json"

    def write(self, event: str, when: datetime | None = None, **fields) -> None:
        when = (when or datetime.now(CT)).astimezone(CT)
        row = {k: "" for k in CSV_FIELDS}
        row["timestamp_ct"] = when.strftime("%Y-%m-%d %H:%M:%S")
        row["event"] = event
        for k, v in fields.items():
            if k in row and v is not None:
                row[k] = v
        new = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
        with self.csv_path.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            if new:
                w.writeheader()
            w.writerow(row)

    # ------------------------------------------------------------- persisted day state
    def save_state(self, state: dict) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.state_path)

    def load_state(self) -> dict:
        if not self.state_path.exists():
            return {}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}

    def state_for_day(self, day: date) -> dict:
        st = self.load_state()
        return st if st.get("day") == day.isoformat() else {}
