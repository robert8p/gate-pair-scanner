# Gate Pair Scanner (No Keys) — v1.3.4

**Version:** v1.3.5

A FastAPI web app that scans Gate spot pairs using **public** Gate API v4 endpoints (no API keys).
It ranks and flags pairs as **PASS** or **DNT (Do Not Trade)** using conservative liquidity + behavior rules.



This version adds **empirical Edge%** columns:

- **Edge +2%** = estimated probability the pair is up **≥ +2%** after the horizon (default **4 hours**)
- **Edge +5%** = estimated probability the pair is up **≥ +5%** after the horizon (default **4 hours**)

Edge% is learned from the app’s own historical scans using stable buckets:
`(market regime) × (score decile) × (liquidity tier)`.

> Important: Score is a quality/execution score (0–100), **not** a probability.  
> Edge% is an empirical estimate and needs samples (it “warms up”).

---


## Reasons column

The **Reasons** column always shows *both*:
- **Good factors** (green badges) that are currently true for the pair (even if the pair is DNT), and
- **Blocking red flags** (red/orange badges) that caused a **DNT** decision.

This makes it easy to see what is good **and** what is preventing a trade.


## If you see an error

If a scan fails (e.g., API rate-limit or temporary network issue), the UI now shows a **red error banner** with the exact message. The service continues running and will recover automatically on the next successful scan.


## Deploy on Render (no Blueprint)

### Render settings
- **Environment:** Python
- **Build command:** `pip install -r requirements.txt`
- **Start command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`

### Recommended (persistent Edge% learning)
If you want Edge% to persist across deploys/restarts:

1. In Render → your service → **Disks** → **Add Disk**
2. Choose a size (e.g. 1GB)
3. Set **Mount Path** to `/var/data`
4. Add Environment Variable:
   - `EDGE_DB_PATH=/var/data/scanner.db`#### Venue comparison (Cheapest Venue)
These are optional. Defaults are chosen to work out-of-the-box, but you should set fee values to your own tier for accuracy.

- `VENUE_COMPARE_ENABLED` (default `true`) — enable/disable venue comparison.
- `VENUES` (default `gate,binance,okx,bybit,kraken`) — comma-separated list of venues to compare.
- `VENUE_ALLOW_ALT_QUOTES` (default `true`) — allow comparing against alternative stable quotes (USDC/USD) if USDT isn’t available.
- `VENUE_ALT_QUOTES` (default `USDT,USDC,USD`) — stable quotes to consider.

Fee assumptions (basis points, taker fee *per side*):
- `GATE_TAKER_FEE_BPS` (default `20`)
- `BINANCE_TAKER_FEE_BPS` (default `10`)
- `OKX_TAKER_FEE_BPS` (default `10`)
- `BYBIT_TAKER_FEE_BPS` (default `10`)
- `KRAKEN_TAKER_FEE_BPS` (default `26`)

Notes:
- “Cheapest” is estimated as **spread + 2×taker_fee** (bps). It does not include deposits/withdrawals, rebates, or VIP tiers.
- If an exchange API is blocked/unavailable from your region, remove it from `VENUES`.


If you skip the disk, the app still runs, but Edge% stats reset when the container is rebuilt.

---

## Local run (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000

---

## Environment variables

### Scanning
- `SCAN_INTERVAL_S` (default: 60)
- `DEEP_SCAN_LIMIT` (default: 650) — how many pairs are deep-scanned each cycle
- `QUOTE_CURRENCIES` (default: `USDT,USD`) — quotes to include
- `MIN_QUOTE_VOL_24H` (default: 250000)

### Strict DNT rules (liquidity/execution)
- `MAX_SPREAD_BPS` (default: 35)
- `MIN_DEPTH_USD_1PCT` (default: 50000)
- `TEST_NOTIONAL_USD` (default: 250)
- `MAX_SLIPPAGE_PCT` (default: 0.8)

### Indicators
- `MAX_RSI` (default: 72)
- `VWAP_OVEREXT_PCT` (default: 1.5)
- `CANDLE_INTERVAL` (default: 5m)
- `CANDLE_LIMIT` (default: 220)

### Empirical Edge%
- `EDGE_HORIZON_MINUTES` (default: 240)
- `EDGE_EVAL_INTERVAL_S` (default: 120)
- `EDGE_MIN_SAMPLES_SHOW` (default: 200)
- `EDGE_DB_PATH` (default: `./data/scanner.db`)


## Alpha filtering

By default the scanner excludes stablecoin bases (e.g., USDT/USDC/DAI/etc.) and requires a minimum 4h ATR%% (volatility) so that ultra-stable pairs do not appear as PASS.

Environment variables:
- `EXCLUDE_BASES` (default: stablecoin bases list)
- `MIN_ATR_4H_PCT` (default: 0.6) — pairs below this are flagged DNT with reason "Low volatility"



## Troubleshooting

### Edge loop error: `scanner missing edge_evaluate_due`
This happens when only some files were updated (e.g., `app/main.py` updated but `app/scanner.py` did not). Fix by **replacing the entire repo contents** with the latest zip (delete old files first), then redeploy.
