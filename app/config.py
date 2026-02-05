from __future__ import annotations
import os


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1","true","yes","y","on")


# Gate API base
GATE_BASE_URL = os.getenv("GATE_BASE_URL", "https://api.gateio.ws/api/v4")

# Universe / scan sizing
DEEP_SCAN_LIMIT = int(os.getenv("DEEP_SCAN_LIMIT", "650"))  # deep-scan at least 500 by default
QUOTE_CURRENCIES = [q.strip().upper() for q in os.getenv("QUOTE_CURRENCIES", "USDT,USDC").split(",") if q.strip()]


# Exclude bases (defaults remove stablecoin bases to avoid "no-alpha" PASS rows)
EXCLUDE_BASES = [b.strip().upper() for b in os.getenv("EXCLUDE_BASES", "USDT,USDC,DAI,FDUSD,TUSD,GUSD,USDP,USDD,FRAX,BUSD,EURC,USDE,USTC,USDJ,USDN,USD1,USDS").split(",") if b.strip()]

# Safety / liquidity filters
MIN_QUOTE_VOL_24H = float(os.getenv("MIN_QUOTE_VOL_24H", "150000"))  # in quote currency
MAX_SPREAD_BPS = float(os.getenv("MAX_SPREAD_BPS", "35"))            # hard fail
MIN_DEPTH_USD_1PCT = float(os.getenv("MIN_DEPTH_USD_1PCT", "25000")) # per side within ±1%

# Execution slippage estimate
TEST_NOTIONAL_USD = float(os.getenv("TEST_NOTIONAL_USD", "1000"))
MAX_SLIPPAGE_PCT = float(os.getenv("MAX_SLIPPAGE_PCT", "0.50"))      # 0.50% hard fail

# Candles
CANDLE_INTERVAL = os.getenv("CANDLE_INTERVAL", "5m")                 # Gate intervals like 1m,5m,15m,1h
CANDLE_LIMIT = int(os.getenv("CANDLE_LIMIT", "120"))                # last N candles (5m*120=10h)
RSI_PERIOD = int(os.getenv("RSI_PERIOD", "14"))
MAX_RSI = float(os.getenv("MAX_RSI", "76"))                          # overbought hard fail
VWAP_OVEREXT_PCT = float(os.getenv("VWAP_OVEREXT_PCT", "2.2"))       # % above VWAP hard fail

MIN_ATR_4H_PCT = float(os.getenv("MIN_ATR_4H_PCT", "0.6"))         # minimum 4h ATR% required (filters out stables/no-move pairs)

# Market regime filter (BTC)
REGIME_PAIR = os.getenv("REGIME_PAIR", "BTC_USDT")
REGIME_INTERVAL = os.getenv("REGIME_INTERVAL", "15m")
REGIME_CANDLE_LIMIT = int(os.getenv("REGIME_CANDLE_LIMIT", "80"))    # ~20h
REGIME_RSI_RISKOFF = float(os.getenv("REGIME_RSI_RISKOFF", "45"))

# Rate limiting
MAX_CONCURRENCY = int(os.getenv("MAX_CONCURRENCY", "6"))
MIN_REQUEST_INTERVAL_S = float(os.getenv("MIN_REQUEST_INTERVAL_S", "0.2"))
RETRY_429_BACKOFF_S = float(os.getenv("RETRY_429_BACKOFF_S", "1.0"))

# App behavior
SCAN_INTERVAL_S = int(os.getenv("SCAN_INTERVAL_S", "180"))
PASS_SCORE_THRESHOLD = float(os.getenv("PASS_SCORE_THRESHOLD", "78"))

# Edge calibration (Option 1 - empirical buckets)
EDGE_HORIZON_MINUTES = int(os.getenv("EDGE_HORIZON_MINUTES", "240"))  # 4h default
EDGE_EVAL_INTERVAL_S = int(os.getenv("EDGE_EVAL_INTERVAL_S", "120"))  # how often to evaluate matured events
EDGE_MIN_SAMPLES_SHOW = int(os.getenv("EDGE_MIN_SAMPLES_SHOW", "200"))  # hide Edge% until bucket has at least this many samples
EDGE_DB_PATH = os.getenv("EDGE_DB_PATH", os.getenv("DB_PATH", "./data/scanner.db"))

# Internal: bucket shape
EDGE_SCORE_DECILES = int(os.getenv("EDGE_SCORE_DECILES", "10"))  # 10 = 0-9 deciles


# ---------------- Venue comparison (cheapest exchange estimate) ----------------
# Computes an estimated all-in round-trip cost (spread + 2*taker_fee) across venues.
# No API keys required; uses public market data endpoints.

VENUE_COMPARE_ENABLED = _bool("VENUE_COMPARE_ENABLED", True)
VENUES = [v.strip().lower() for v in os.getenv("VENUES", "gate,binance,okx,bybit,kraken").split(",") if v.strip()]
VENUE_ALLOW_ALT_QUOTES = _bool("VENUE_ALLOW_ALT_QUOTES", True)
VENUE_ALT_QUOTES = [q.strip().upper() for q in os.getenv("VENUE_ALT_QUOTES", "USDT,USDC,USD").split(",") if q.strip()]

BINANCE_BASE_URL = os.getenv("BINANCE_BASE_URL", "https://api.binance.com")
OKX_BASE_URL = os.getenv("OKX_BASE_URL", "https://www.okx.com")
BYBIT_BASE_URL = os.getenv("BYBIT_BASE_URL", "https://api.bybit.com")
KRAKEN_BASE_URL = os.getenv("KRAKEN_BASE_URL", "https://api.kraken.com")

# Default taker fee assumptions in basis points (bps). Adjust to YOUR fee tier for accuracy.
GATE_TAKER_FEE_BPS = float(os.getenv("GATE_TAKER_FEE_BPS", "20"))
BINANCE_TAKER_FEE_BPS = float(os.getenv("BINANCE_TAKER_FEE_BPS", "10"))
OKX_TAKER_FEE_BPS = float(os.getenv("OKX_TAKER_FEE_BPS", "10"))
BYBIT_TAKER_FEE_BPS = float(os.getenv("BYBIT_TAKER_FEE_BPS", "10"))
KRAKEN_TAKER_FEE_BPS = float(os.getenv("KRAKEN_TAKER_FEE_BPS", "26"))

