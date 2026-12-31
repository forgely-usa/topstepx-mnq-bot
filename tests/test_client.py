from datetime import datetime, timezone

import pytest
import requests

from bot.client import (
    ORDER_TYPE_LIMIT,
    ORDER_TYPE_MARKET,
    ORDER_TYPE_STOP,
    SIDE_BUY,
    SIDE_SELL,
    ProjectXAPIError,
    ProjectXAuthError,
    ProjectXClient,
    ProjectXNetworkError,
)


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {"success": True, "errorCode": 0}
        self.text = text

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make(responses, dry_run=False):
    sess = FakeSession(responses)
    c = ProjectXClient("user1", "key1", dry_run=dry_run, session=sess, sleep=lambda s: None)
    return c, sess


LOGIN_OK = FakeResponse(200, {"token": "tok-1", "success": True, "errorCode": 0, "errorMessage": None})


def test_login_payload_and_url():
    c, s = make([LOGIN_OK])
    assert c.authenticate() == "tok-1"
    call = s.calls[0]
    assert call["url"] == "https://api.topstepx.com/api/Auth/loginKey"
    assert call["json"] == {"userName": "user1", "apiKey": "key1"}
    assert "Authorization" not in call["headers"]


def test_login_failure_reports_error():
    c, _ = make([FakeResponse(200, {"token": None, "success": False, "errorCode": 3})])
    with pytest.raises(ProjectXAuthError):
        c.authenticate()


def test_missing_credentials():
    c = ProjectXClient("", "", session=FakeSession([]))
    with pytest.raises(ProjectXAuthError):
        c.authenticate()


def test_account_search_payload_and_bearer():
    c, s = make([LOGIN_OK, FakeResponse(200, {"accounts": [{"id": 1, "name": "PRAC"}], "success": True})])
    accts = c.search_accounts(True)
    assert accts[0]["name"] == "PRAC"
    call = s.calls[1]
    assert call["url"].endswith("/api/Account/search")
    assert call["json"] == {"onlyActiveAccounts": True}
    assert call["headers"]["Authorization"] == "Bearer tok-1"


def test_contract_search_payload():
    c, s = make([LOGIN_OK, FakeResponse(200, {"contracts": [
        {"id": "CON.F.US.MNQ.H27", "symbolId": "F.US.MNQ", "activeContract": True, "tickSize": 0.25, "tickValue": 0.5},
        {"id": "CON.F.US.NQG.F27", "symbolId": "F.US.NQG", "activeContract": True},
    ], "success": True})])
    c.authenticate()
    got = c.find_active_contract("MNQ")
    assert got["id"] == "CON.F.US.MNQ.H27"
    assert s.calls[1]["url"].endswith("/api/Contract/search")
    assert s.calls[1]["json"] == {"searchText": "MNQ", "live": False}


def test_retrieve_bars_payload():
    c, s = make([LOGIN_OK, FakeResponse(200, {"bars": [], "success": True})])
    c.authenticate()
    start = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)
    end = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)
    c.retrieve_bars("CON.F.US.MNQ.H27", start, end)
    p = s.calls[1]["json"]
    assert s.calls[1]["url"].endswith("/api/History/retrieveBars")
    assert p == {
        "contractId": "CON.F.US.MNQ.H27",
        "live": False,
        "startTime": "2026-12-28T14:30:00Z",
        "endTime": "2026-12-28T20:00:00Z",
        "unit": 2,
        "unitNumber": 5,
        "limit": 5000,
        "includePartialBar": False,
    }


def test_place_market_order_payload():
    c, s = make([LOGIN_OK, FakeResponse(200, {"orderId": 42, "success": True})])
    c.authenticate()
    r = c.place_market_order(7, "CON.F.US.MNQ.H27", SIDE_BUY, 2, "tag1")
    assert r["orderId"] == 42
    p = s.calls[1]["json"]
    assert s.calls[1]["url"].endswith("/api/Order/place")
    assert p["accountId"] == 7 and p["contractId"] == "CON.F.US.MNQ.H27"
    assert p["type"] == ORDER_TYPE_MARKET and p["side"] == 0 and p["size"] == 2
    assert p["customTag"] == "tag1"
    assert "stopLossBracket" not in p and "takeProfitBracket" not in p


def test_stop_and_limit_payloads():
    c, s = make([LOGIN_OK, FakeResponse(200, {"orderId": 1, "success": True}),
                 FakeResponse(200, {"orderId": 2, "success": True})])
    c.authenticate()
    c.place_stop_order(7, "C", SIDE_SELL, 2, 19950.0)
    c.place_limit_order(7, "C", SIDE_SELL, 2, 20100.0)
    assert s.calls[1]["json"]["type"] == ORDER_TYPE_STOP and s.calls[1]["json"]["stopPrice"] == 19950.0
    assert s.calls[1]["json"]["side"] == 1
    assert s.calls[2]["json"]["type"] == ORDER_TYPE_LIMIT and s.calls[2]["json"]["limitPrice"] == 20100.0


def test_native_bracket_payload_when_requested():
    c, s = make([LOGIN_OK, FakeResponse(200, {"orderId": 1, "success": True})])
    c.authenticate()
    c.place_order(7, "C", ORDER_TYPE_MARKET, SIDE_BUY, 1, stop_loss_bracket_ticks=40, take_profit_bracket_ticks=80)
    p = s.calls[1]["json"]
    assert p["stopLossBracket"] == {"ticks": 40, "type": 4}
    assert p["takeProfitBracket"] == {"ticks": 80, "type": 1}


def test_order_rejected_raises():
    c, _ = make([LOGIN_OK, FakeResponse(200, {"orderId": 9, "success": False, "errorCode": 2,
                                              "errorMessage": "Brackets cannot be used with Position Brackets."})])
    c.authenticate()
    with pytest.raises(ProjectXAPIError) as ei:
        c.place_market_order(7, "C", SIDE_BUY, 1)
    assert ei.value.error_code == 2


def test_cancel_open_orders_positions_close_trades_payloads():
    ok = {"success": True}
    c, s = make([LOGIN_OK,
                 FakeResponse(200, {"orders": [], **ok}),
                 FakeResponse(200, ok),
                 FakeResponse(200, {"positions": [], **ok}),
                 FakeResponse(200, ok),
                 FakeResponse(200, {"trades": [], **ok})])
    c.authenticate()
    c.search_open_orders(7)
    c.cancel_order(7, 55)
    c.search_open_positions(7)
    c.close_contract(7, "C")
    st = datetime(2026, 12, 27, 23, 0, tzinfo=timezone.utc)
    c.search_trades(7, st)
    urls = [x["url"].rsplit("/api/", 1)[1] for x in s.calls[1:]]
    assert urls == ["Order/searchOpen", "Order/cancel", "Position/searchOpen", "Position/closeContract", "Trade/search"]
    assert s.calls[1]["json"] == {"accountId": 7}
    assert s.calls[2]["json"] == {"accountId": 7, "orderId": 55}
    assert s.calls[4]["json"] == {"accountId": 7, "contractId": "C"}
    assert s.calls[5]["json"] == {"accountId": 7, "startTimestamp": "2026-12-27T23:00:00Z"}


def test_close_contract_position_not_found_is_ok():
    c, _ = make([LOGIN_OK, FakeResponse(200, {"success": False, "errorCode": 2})])
    c.authenticate()
    assert c.close_contract(7, "C")["errorCode"] == 2


def test_reauth_on_401():
    c, s = make([LOGIN_OK,
                 FakeResponse(401, {}),
                 FakeResponse(200, {"token": "tok-2", "success": True}),
                 FakeResponse(200, {"accounts": [], "success": True})])
    c.authenticate()
    c.search_accounts()
    assert s.calls[-1]["headers"]["Authorization"] == "Bearer tok-2"


def test_retry_on_network_error_for_reads():
    c, s = make([LOGIN_OK, requests.ConnectionError("boom"), FakeResponse(200, {"accounts": [], "success": True})])
    c.authenticate()
    assert c.search_accounts() == []
    assert len(s.calls) == 3


def test_no_retry_on_network_error_for_order_place():
    c, s = make([LOGIN_OK, requests.Timeout("slow")])
    c.authenticate()
    with pytest.raises(ProjectXNetworkError):
        c.place_market_order(7, "C", SIDE_BUY, 1)
    assert len(s.calls) == 2  # no duplicate order attempt


def test_retry_on_429():
    c, s = make([LOGIN_OK, FakeResponse(429, {}), FakeResponse(200, {"positions": [], "success": True})])
    c.authenticate()
    assert c.search_open_positions(7) == []


def test_dry_run_never_sends_mutations():
    c, s = make([LOGIN_OK], dry_run=True)
    c.authenticate()
    r = c.place_market_order(7, "C", SIDE_BUY, 2)
    assert r["simulated"] is True and r["orderId"]
    assert c.cancel_order(7, 1)["simulated"] is True
    assert c.close_contract(7, "C")["simulated"] is True
    assert len(s.calls) == 1  # only login
    assert [p for p, _ in c.simulated_requests] == ["/api/Order/place", "/api/Order/cancel", "/api/Position/closeContract"]


def test_validate_session_updates_token():
    c, s = make([LOGIN_OK, FakeResponse(200, {"success": True, "errorCode": 0, "newToken": "tok-new"})])
    c.authenticate()
    assert c.validate_session() == "tok-new"
    assert s.calls[1]["url"].endswith("/api/Auth/validate")
    assert c.token == "tok-new"
