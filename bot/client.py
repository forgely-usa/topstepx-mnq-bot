"""Thin wrapper around the official ProjectX Gateway API used by TopstepX.

Verified against the official documentation (December 2026):
  * Connection URLs:   https://gateway.docs.projectx.com/docs/getting-started/connection-urls
                       API endpoint https://api.topstepx.com
  * Auth (API key):    https://gateway.docs.projectx.com/docs/getting-started/authenticate/authenticate-api-key
                       POST /api/Auth/loginKey  {"userName", "apiKey"} -> {"token", "success", "errorCode"}
                       Tokens last 24 hours.
  * Validate session:  https://gateway.docs.projectx.com/docs/getting-started/validate-session
                       POST /api/Auth/validate -> {"newToken", ...}
  * Accounts:          https://gateway.docs.projectx.com/docs/api-reference/account/search-accounts
                       POST /api/Account/search {"onlyActiveAccounts"}
  * Contracts:         https://gateway.docs.projectx.com/docs/api-reference/market-data/search-contracts
                       POST /api/Contract/search {"searchText", "live"}
                       https://gateway.docs.projectx.com/docs/api-reference/market-data/available-contracts
                       POST /api/Contract/available {"live"}
  * Bars:              https://gateway.docs.projectx.com/docs/api-reference/market-data/retrieve-bars
                       POST /api/History/retrieveBars
  * Orders:            https://gateway.docs.projectx.com/docs/api-reference/order/order-place
                       POST /api/Order/place
                       https://gateway.docs.projectx.com/docs/api-reference/order/order-search-open
                       POST /api/Order/searchOpen {"accountId"}
                       https://gateway.docs.projectx.com/docs/api-reference/order/order-search
                       POST /api/Order/search {"accountId", "startTimestamp", "endTimestamp"}
                       https://gateway.docs.projectx.com/docs/api-reference/order/order-cancel
                       POST /api/Order/cancel {"accountId", "orderId"}
  * Positions:         https://gateway.docs.projectx.com/docs/api-reference/positions/search-open-positions
                       POST /api/Position/searchOpen {"accountId"}
                       https://gateway.docs.projectx.com/docs/api-reference/positions/close-positions
                       POST /api/Position/closeContract {"accountId", "contractId"}
  * Trades:            POST /api/Trade/search {"accountId", "startTimestamp", "endTimestamp"}
  * Rate limits:       https://gateway.docs.projectx.com/docs/getting-started/rate-limits
                       retrieveBars 50 req / 30 s, everything else 200 req / 60 s.
  * Swagger spec:      https://api.topstepx.com/swagger/v1/swagger.json (enum values)

Enums (from the swagger spec / docs):
  AggregateBarUnit: 1=Second 2=Minute 3=Hour 4=Day 5=Week 6=Month (0=Unspecified, 7=Tick)
  OrderType:   1=Limit 2=Market 3=StopLimit 4=Stop 5=TrailingStop 6=JoinBid 7=JoinAsk
  OrderSide:   0=Bid (buy) 1=Ask (sell)
  OrderStatus: 0=None 1=Open 2=Filled 3=Cancelled 4=Expired 5=Rejected 6=Pending
               7=PendingCancellation 8=Suspended
  PositionType: 0=Undefined 1=Long 2=Short
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import requests

log = logging.getLogger("bot.client")

# ---- enums -----------------------------------------------------------------
UNIT_SECOND, UNIT_MINUTE, UNIT_HOUR, UNIT_DAY, UNIT_WEEK, UNIT_MONTH = 1, 2, 3, 4, 5, 6

ORDER_TYPE_LIMIT = 1
ORDER_TYPE_MARKET = 2
ORDER_TYPE_STOP_LIMIT = 3
ORDER_TYPE_STOP = 4
ORDER_TYPE_TRAILING_STOP = 5

SIDE_BUY = 0   # Bid
SIDE_SELL = 1  # Ask

ORDER_STATUS_OPEN = 1
ORDER_STATUS_FILLED = 2
ORDER_STATUS_CANCELLED = 3

POSITION_LONG = 1
POSITION_SHORT = 2

# Endpoints that change orders/positions. These are never blindly retried after a
# timeout or 5xx, because the first attempt may already have been processed.
MUTATING_PATHS = {
    "/api/Order/place",
    "/api/Order/cancel",
    "/api/Order/modify",
    "/api/Position/closeContract",
    "/api/Position/partialCloseContract",
}


class ProjectXError(RuntimeError):
    """Base error for API problems."""


class ProjectXAuthError(ProjectXError):
    """Login failed or the session could not be renewed."""


class ProjectXAPIError(ProjectXError):
    """The API answered with success=false."""

    def __init__(self, path: str, error_code: Any, message: Any, payload: dict | None = None):
        super().__init__(f"{path} failed: errorCode={error_code} errorMessage={message}")
        self.path = path
        self.error_code = error_code
        self.message = message
        self.payload = payload or {}


class ProjectXNetworkError(ProjectXError):
    """Network failure / timeout after retries."""


def iso_utc(dt: datetime) -> str:
    """Format a datetime as ISO-8601 UTC with a trailing Z (the format used in the docs)."""
    if dt.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ProjectXClient:
    def __init__(
        self,
        username: str,
        api_key: str,
        base_url: str = "https://api.topstepx.com",
        dry_run: bool = True,
        timeout: float = 15.0,
        max_retries: int = 3,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.username = username
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.dry_run = dry_run
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.session = session or requests.Session()
        self._sleep = sleep
        self.token: str | None = None
        self.token_obtained_at: float | None = None
        # dry-run bookkeeping (simulated order ids start high to avoid clashing with real ids)
        self._sim_next_id = 900_000_000
        self.simulated_requests: list[tuple[str, dict]] = []

    # ------------------------------------------------------------------ auth
    def authenticate(self) -> str:
        if not self.username or not self._api_key:
            raise ProjectXAuthError(
                "Missing TOPSTEPX_USERNAME or TOPSTEPX_API_KEY. Copy .env.example to .env and fill them in."
            )
        data = self._raw_post(
            "/api/Auth/loginKey",
            {"userName": self.username, "apiKey": self._api_key},
            auth=False,
        )
        if not data.get("success") or not data.get("token"):
            code = data.get("errorCode")
            hint = {
                3: "Invalid credentials: use your TopstepX login username (not email) and a current API key.",
                7: "Agreements not signed: log in to TopstepX and accept the pending agreements.",
                9: "No active API subscription: subscribe to ProjectX API Access and link it to TopstepX.",
                10: "API key authentication is disabled for this firm.",
            }.get(code, "")
            raise ProjectXAuthError(
                f"Login failed (errorCode={code}, errorMessage={data.get('errorMessage')}). {hint}".strip()
            )
        self.token = data["token"]
        self.token_obtained_at = time.time()
        log.info("Authenticated with ProjectX Gateway API.")
        return self.token

    def validate_session(self) -> str | None:
        """Refresh the token via /api/Auth/validate. Returns the new token or None."""
        if not self.token:
            return None
        try:
            data = self._raw_post("/api/Auth/validate", {}, auth=True, allow_401=True)
        except ProjectXError as exc:
            log.warning("Session validate failed: %s", exc)
            return None
        if data.get("_http_status") == 401 or not data.get("success"):
            return None
        new = data.get("newToken")
        if new:
            self.token = new
            self.token_obtained_at = time.time()
        return self.token

    def refresh_if_old(self, max_age_seconds: float = 20 * 3600) -> None:
        """Proactively refresh a token older than ~20h (tokens expire after 24h)."""
        if self.token_obtained_at and time.time() - self.token_obtained_at > max_age_seconds:
            if not self.validate_session():
                self.authenticate()

    # ------------------------------------------------------------------ http
    def _raw_post(
        self,
        path: str,
        payload: dict,
        auth: bool = True,
        allow_401: bool = False,
        retry_transient: bool = True,
    ) -> dict:
        url = f"{self.base_url}{path}"
        attempt = 0
        reauthed = False
        while True:
            attempt += 1
            headers = {"accept": "application/json", "Content-Type": "application/json"}
            if auth:
                if not self.token:
                    self.authenticate()
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                resp = self.session.post(url, json=payload, headers=headers, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                if retry_transient and attempt < self.max_retries:
                    wait = min(2 ** attempt, 10)
                    log.warning("Network error on %s (%s); retry %d in %ss", path, exc.__class__.__name__, attempt, wait)
                    self._sleep(wait)
                    continue
                raise ProjectXNetworkError(f"Network error calling {path}: {exc}") from exc

            status = resp.status_code
            if status == 401 and auth:
                if not reauthed:
                    reauthed = True
                    log.info("Got 401 on %s; re-authenticating.", path)
                    self.token = None
                    self.authenticate()
                    continue
                if allow_401:
                    return {"_http_status": 401, "success": False}
                raise ProjectXAuthError(f"Unauthorized (401) on {path} after re-login.")
            if status == 429 or status >= 500:
                if retry_transient and attempt < self.max_retries:
                    wait = min(2 ** attempt, 15)
                    log.warning("HTTP %s on %s; retry %d in %ss", status, path, attempt, wait)
                    self._sleep(wait)
                    continue
                raise ProjectXNetworkError(f"HTTP {status} from {path}")
            if status >= 400:
                raise ProjectXError(f"HTTP {status} from {path}: {resp.text[:300]}")
            try:
                data = resp.json()
            except ValueError as exc:
                raise ProjectXError(f"Non-JSON response from {path}: {resp.text[:200]}") from exc
            if not isinstance(data, dict):
                raise ProjectXError(f"Unexpected response from {path}")
            return data

    def _post(self, path: str, payload: dict, check_success: bool = True) -> dict:
        mutating = path in MUTATING_PATHS
        data = self._raw_post(path, payload, auth=True, retry_transient=not mutating)
        if check_success and not data.get("success", False):
            raise ProjectXAPIError(path, data.get("errorCode"), data.get("errorMessage"), data)
        return data

    def _simulate(self, path: str, payload: dict, extra: dict | None = None) -> dict:
        self.simulated_requests.append((path, dict(payload)))
        log.info("[DRY RUN] Would POST %s %s", path, payload)
        out = {"success": True, "errorCode": 0, "errorMessage": None, "simulated": True}
        if extra:
            out.update(extra)
        return out

    # ------------------------------------------------------------------ accounts / contracts
    def search_accounts(self, only_active: bool = True) -> list[dict]:
        data = self._post("/api/Account/search", {"onlyActiveAccounts": bool(only_active)})
        return list(data.get("accounts") or [])

    def search_contracts(self, search_text: str, live: bool = False) -> list[dict]:
        data = self._post("/api/Contract/search", {"searchText": search_text, "live": bool(live)})
        return list(data.get("contracts") or [])

    def available_contracts(self, live: bool = False) -> list[dict]:
        data = self._post("/api/Contract/available", {"live": bool(live)})
        return list(data.get("contracts") or [])

    def find_active_contract(self, symbol: str = "MNQ", live: bool = False) -> dict:
        """Return the active contract for a product symbol such as MNQ (symbolId 'F.US.MNQ')."""
        symbol = symbol.upper()
        wanted = f"F.US.{symbol}"
        candidates = self.search_contracts(symbol, live=live)
        matches = [c for c in candidates if str(c.get("symbolId", "")).upper() == wanted]
        if not matches:
            matches = [
                c for c in self.available_contracts(live=live)
                if str(c.get("symbolId", "")).upper() == wanted
            ]
        if not matches:
            raise ProjectXError(f"No contract found for {symbol}")
        active = [c for c in matches if c.get("activeContract")]
        chosen = (active or matches)[0]
        return chosen

    # ------------------------------------------------------------------ history
    def retrieve_bars(
        self,
        contract_id: str,
        start: datetime,
        end: datetime,
        unit: int = UNIT_MINUTE,
        unit_number: int = 5,
        limit: int = 5000,
        live: bool = False,
        include_partial_bar: bool = False,
    ) -> list[dict]:
        payload = {
            "contractId": contract_id,
            "live": bool(live),
            "startTime": iso_utc(start),
            "endTime": iso_utc(end),
            "unit": int(unit),
            "unitNumber": int(unit_number),
            "limit": int(min(limit, 20000)),
            "includePartialBar": bool(include_partial_bar),
        }
        data = self._post("/api/History/retrieveBars", payload)
        return list(data.get("bars") or [])

    # ------------------------------------------------------------------ orders
    def place_order(
        self,
        account_id: int,
        contract_id: str,
        order_type: int,
        side: int,
        size: int,
        limit_price: float | None = None,
        stop_price: float | None = None,
        custom_tag: str | None = None,
        stop_loss_bracket_ticks: int | None = None,
        take_profit_bracket_ticks: int | None = None,
    ) -> dict:
        """POST /api/Order/place.

        Bracket objects are only accepted when the account uses Auto OCO Brackets
        (Settings > Risk Settings). In the default Position Brackets mode the docs say the
        order is rejected with errorCode 2 BUT "the rejected order is still created and its
        ID is returned". The bot therefore does not send bracket objects by default and
        manages its own stop / target orders instead.
        """
        if size <= 0:
            raise ValueError("size must be positive")
        payload: dict[str, Any] = {
            "accountId": int(account_id),
            "contractId": contract_id,
            "type": int(order_type),
            "side": int(side),
            "size": int(size),
            "limitPrice": limit_price,
            "stopPrice": stop_price,
            "trailPrice": None,
            "customTag": custom_tag,
        }
        if stop_loss_bracket_ticks is not None:
            payload["stopLossBracket"] = {"ticks": int(stop_loss_bracket_ticks), "type": ORDER_TYPE_STOP}
        if take_profit_bracket_ticks is not None:
            payload["takeProfitBracket"] = {"ticks": int(take_profit_bracket_ticks), "type": ORDER_TYPE_LIMIT}
        if self.dry_run:
            self._sim_next_id += 1
            return self._simulate("/api/Order/place", payload, {"orderId": self._sim_next_id})
        return self._post("/api/Order/place", payload)

    def place_market_order(self, account_id: int, contract_id: str, side: int, size: int, tag: str | None = None) -> dict:
        return self.place_order(account_id, contract_id, ORDER_TYPE_MARKET, side, size, custom_tag=tag)

    def place_stop_order(self, account_id: int, contract_id: str, side: int, size: int, stop_price: float, tag: str | None = None) -> dict:
        return self.place_order(account_id, contract_id, ORDER_TYPE_STOP, side, size, stop_price=stop_price, custom_tag=tag)

    def place_limit_order(self, account_id: int, contract_id: str, side: int, size: int, limit_price: float, tag: str | None = None) -> dict:
        return self.place_order(account_id, contract_id, ORDER_TYPE_LIMIT, side, size, limit_price=limit_price, custom_tag=tag)

    def search_open_orders(self, account_id: int) -> list[dict]:
        data = self._post("/api/Order/searchOpen", {"accountId": int(account_id)})
        return list(data.get("orders") or [])

    def search_orders(self, account_id: int, start: datetime, end: datetime | None = None) -> list[dict]:
        payload: dict[str, Any] = {"accountId": int(account_id), "startTimestamp": iso_utc(start)}
        if end is not None:
            payload["endTimestamp"] = iso_utc(end)
        data = self._post("/api/Order/search", payload)
        return list(data.get("orders") or [])

    def cancel_order(self, account_id: int, order_id: int) -> dict:
        payload = {"accountId": int(account_id), "orderId": int(order_id)}
        if self.dry_run:
            return self._simulate("/api/Order/cancel", payload)
        return self._post("/api/Order/cancel", payload)

    # ------------------------------------------------------------------ positions
    def search_open_positions(self, account_id: int) -> list[dict]:
        data = self._post("/api/Position/searchOpen", {"accountId": int(account_id)})
        return list(data.get("positions") or [])

    def close_contract(self, account_id: int, contract_id: str) -> dict:
        payload = {"accountId": int(account_id), "contractId": contract_id}
        if self.dry_run:
            return self._simulate("/api/Position/closeContract", payload)
        # errorCode 2 = PositionNotFound: already flat, which is fine for a flatten.
        data = self._post("/api/Position/closeContract", payload, check_success=False)
        if not data.get("success") and data.get("errorCode") != 2:
            raise ProjectXAPIError("/api/Position/closeContract", data.get("errorCode"), data.get("errorMessage"), data)
        return data

    # ------------------------------------------------------------------ trades
    def search_trades(self, account_id: int, start: datetime, end: datetime | None = None) -> list[dict]:
        payload: dict[str, Any] = {"accountId": int(account_id), "startTimestamp": iso_utc(start)}
        if end is not None:
            payload["endTimestamp"] = iso_utc(end)
        data = self._post("/api/Trade/search", payload)
        return list(data.get("trades") or [])
