# TopstepX MNQ Trading Bot (runs locally on your Windows PC)

A small Python bot that connects to **TopstepX through the official ProjectX Gateway API** and trades **MNQ** (Micro E-mini Nasdaq-100) with two intraday strategies and strict risk guardrails sized for a **150K account**.

> **Run it on your own PC.** Topstep's API terms say all trading activity must originate from your personal device, and using a VPS, VPN, or remote server can lead to suspension. Don't run this bot on a cloud server.
>
> Start with **DRY_RUN=true**, then move to your **Practice account**. Practice accounts are free 150K simulated accounts.

---

## What it does

| | Strategy A: NY Opening Range Breakout (ORB) | Strategy B: VWAP / EMA Trend Pullback |
|---|---|---|
| Bars | 5-minute, evaluated on bar close | 5-minute, evaluated on bar close |
| Setup | Opening range = high/low of 8:30-8:45 AM CT | 9 EMA, 21 EMA, session VWAP (anchored at 8:30 AM CT) |
| Entry window | 8:45-10:30 AM CT | 8:50-11:30 AM CT (+ optional 12:30-2:30 PM CT) |
| Long | 5-min close above OR high **and** above VWAP | 9 EMA > 21 EMA, close > VWAP, bar dips into the VWAP / EMA zone, bullish close back above 9 EMA |
| Short | 5-min close below OR low **and** below VWAP | Mirror image |
| Filter | Skip if OR is < 15 or > 120 points | none |
| Stop | Opposite side of OR, capped at 45 pts ($90 per MNQ) | 1.5 x ATR(14), clamped to 15-40 pts |
| Target | 2.0 R | 1.8 R |
| Limit | 1 ORB trade per day | 2 pullback trades per day |

Both strategies can be turned on or off in `config.yaml`. A coordinator makes sure only **one position is open at a time**. If both strategies signal opposite directions on the same bar, both are skipped. If they agree, the ORB signal is used.

### Default risk guardrails (150K account, $4,500 trailing max loss limit)

- **2 MNQ** per trade, hard cap **3** (the bot refuses to start if `contracts` > `max_contracts`)
- **Daily max loss $500** (realized + open P&L): flattens and locks out for the rest of the day
- **Daily profit target $1,200** (optional): flattens and locks out to protect consistency
- **Max 3 trades per day**
- **3:00 PM CT auto-flatten**: closes positions and cancels working MNQ orders, 10 minutes before Topstep's 3:10 PM CT cutoff. No new entries after 2:45 PM CT.
- **Practice-account safety lock**: with `DRY_RUN=false`, the bot refuses to trade an account whose name doesn't contain `PRAC` or `PRACTICE`, unless you set `require_practice_account: false`
- **Protective orders**: after a market entry fills, the bot places a stop order and a limit target on the account. If one fills, the other is cancelled. If price trades through the stop while still in position, or the stop order goes missing, the bot flattens.
- Daily counters and lockouts are saved in `logs/state.json`, so restarting the bot doesn't reset them.

MNQ specs: tick size 0.25, $0.50 per tick, $2.00 per point.

---

## Setup on Windows (about 10 minutes)

### 1. Install Python
Install **Python 3.10 or newer** from https://www.python.org/downloads/. On the first installer screen, tick **"Add python.exe to PATH"**.

### 2. Get your ProjectX API key
1. Subscribe to **ProjectX API Access** in your ProjectX Dashboard (Subscriptions). It costs $29/month, or **$14.50/month with promo code `topstep`**.
2. Link the subscription to your TopstepX profile (subscribing and linking are separate steps).
3. In TopstepX, go to **Settings -> API** (https://topstepx.com/settings?tab=api) and click **Add API Key**. Copy the key.
4. Make sure your **Practice account** is activated (Topstep Dashboard -> Accounts -> Add-ons -> Practice Account).

### 3. Create your .env file
1. Unzip this project, for example to `C:\topstepx-mnq-bot`.
2. Copy `.env.example` and rename the copy to `.env`.
3. Open `.env` in Notepad and fill in:
   ```
   TOPSTEPX_USERNAME=your_topstepx_login_username
   TOPSTEPX_API_KEY=your_api_key
   DRY_RUN=true
   ```
   Use your TopstepX **username**, not your email address. Never share your `.env` file.

### 4. Check the connection (no orders are placed)
Open a Command Prompt in the project folder and run:
```
run_windows.bat --check
```
This creates a virtual environment, installs the requirements, logs in, lists your accounts (with ids and whether each passes the Practice check), finds the active MNQ contract, and fetches recent 5-minute bars. If the Practice account isn't picked automatically, copy its **id** into `TOPSTEPX_ACCOUNT_ID=` in `.env`.

### 5. Run in DRY_RUN mode
Leave `DRY_RUN=true` in `.env` and run:
```
run_windows.bat
```
The bot reads real market data and logs every signal and simulated entry/exit, but **sends no orders**. Simulated trades go to `logs/trades.csv`. Let it run for several sessions during market hours (8:30 AM-3:00 PM CT).

### 6. Switch to Practice-account execution
When you're happy with the dry-run results:
1. Set `DRY_RUN=false` in `.env`.
2. Keep `require_practice_account: true` in `config.yaml`.
3. Run `run_windows.bat --check` again to confirm the selected account is your Practice account.
4. Run `run_windows.bat`.

Stop the bot with **Ctrl+C**. If a position is open, it asks whether to flatten it.

---

## Reviewing trades
Every signal, entry, exit, skip, flatten, and lockout is appended to **`logs/trades.csv`**, and the full console output is saved to **`logs/bot.log`**. To review the strategy, send `logs/trades.csv` back (it contains no passwords or API keys).

CSV columns: `timestamp_ct, event, mode, strategy, side, contracts, price, stop, target, pnl_usd, daily_pnl_usd, account, contract, order_id, reason`.

---

## Settings
- `.env`: credentials, account selection, `DRY_RUN`
- `config.yaml`: strategy windows and parameters, risk limits, polling intervals

Times in `config.yaml` are **US Central (CT)**.

## Running the tests
```
.venv\Scripts\python -m pytest -q
```

---

## API reference used (verified December 2026)
- Connection URLs (API endpoint `https://api.topstepx.com`): https://gateway.docs.projectx.com/docs/getting-started/connection-urls
- Auth with API key (`POST /api/Auth/loginKey`): https://gateway.docs.projectx.com/docs/getting-started/authenticate/authenticate-api-key
- Validate/refresh session (`POST /api/Auth/validate`): https://gateway.docs.projectx.com/docs/getting-started/validate-session
- Accounts (`POST /api/Account/search`): https://gateway.docs.projectx.com/docs/api-reference/account/search-accounts
- Contracts (`POST /api/Contract/search`, `POST /api/Contract/available`): https://gateway.docs.projectx.com/docs/api-reference/market-data/search-contracts
- Bars (`POST /api/History/retrieveBars`): https://gateway.docs.projectx.com/docs/api-reference/market-data/retrieve-bars
- Place order (`POST /api/Order/place`): https://gateway.docs.projectx.com/docs/api-reference/order/order-place
- Open orders / cancel (`POST /api/Order/searchOpen`, `POST /api/Order/cancel`): https://gateway.docs.projectx.com/docs/api-reference/order/order-search-open , https://gateway.docs.projectx.com/docs/api-reference/order/order-cancel
- Positions (`POST /api/Position/searchOpen`, `POST /api/Position/closeContract`): https://gateway.docs.projectx.com/docs/api-reference/positions/search-open-positions , https://gateway.docs.projectx.com/docs/api-reference/positions/close-positions
- Trades (`POST /api/Trade/search`): https://api.topstepx.com/swagger/index.html
- Rate limits: https://gateway.docs.projectx.com/docs/getting-started/rate-limits
- Swagger spec (enum values): https://api.topstepx.com/swagger/v1/swagger.json
- TopstepX API access and VPS rule: https://help.topstep.com/en/articles/11187768-topstepx-api-access
- Practice account: https://help.topstep.com/en/articles/8284134-practice-account

### Notes and limitations
- **Brackets:** ProjectX only accepts `stopLossBracket` / `takeProfitBracket` on `/api/Order/place` when the account uses **Auto OCO Brackets**. In the default **Position Brackets** mode the docs say the order is rejected, but "the rejected order is still created and its ID is returned". To avoid accidentally opening an unprotected or duplicate position, the bot doesn't send bracket objects. It places its own stop and target orders after the entry fills.
- **Bar timestamps:** the bot treats each bar's `t` as the bar's open time, and ignores bars that haven't closed yet.
- **Practice account names:** Topstep labels the Practice account "PRACTICE" in the platform. The safety lock accepts any account name containing `PRAC` or `PRACTICE`. Check the exact name with `--check`.
- No strategy is guaranteed to be profitable. These are starter rules to test and review on a Practice account.
