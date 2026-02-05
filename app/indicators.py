from __future__ import annotations
from dataclasses import dataclass
from typing import List, Tuple, Optional, Any, Dict
import math

@dataclass
class OHLCV:
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float  # volume (base or quote depending on API; we treat as "weight")

def _to_float(x: Any) -> float:
    try:
        return float(x)
    except Exception:
        return float("nan")

def parse_gate_candles(raw: List[Any]) -> List[OHLCV]:
    """Gate /spot/candlesticks returns a list. In the wild it can be list-of-lists or list-of-dicts.
    We parse defensively:
      - list: [t, volume, close, high, low, open] OR [t, volume, close, high, low, open, ...]
      - dict: keys among ('t','o','h','l','c','v') or ('timestamp','open','high','low','close','volume')
    We return ascending by time.
    """
    out: List[OHLCV] = []
    for item in raw:
        if isinstance(item, dict):
            t = int(item.get("t") or item.get("timestamp") or item.get("time") or 0)
            o = _to_float(item.get("o") or item.get("open"))
            h = _to_float(item.get("h") or item.get("high"))
            l = _to_float(item.get("l") or item.get("low"))
            c = _to_float(item.get("c") or item.get("close"))
            v = _to_float(item.get("v") or item.get("volume") or item.get("amount") or 0.0)
            if t:
                out.append(OHLCV(t=t, o=o, h=h, l=l, c=c, v=v))
        elif isinstance(item, (list, tuple)) and len(item) >= 6:
            # Heuristic: Gate commonly returns [t, volume, close, high, low, open]
            t = int(item[0])
            v = _to_float(item[1])
            c = _to_float(item[2])
            h = _to_float(item[3])
            l = _to_float(item[4])
            o = _to_float(item[5])
            out.append(OHLCV(t=t, o=o, h=h, l=l, c=c, v=v))
    out.sort(key=lambda x: x.t)
    return out

def rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    gains = []
    losses = []
    for i in range(1, period + 1):
        delta = closes[-(i+1)] - closes[-(i+2)]
        # we built backwards; simpler: compute forward last period
    # redo forward
    deltas = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    last = deltas[-period:]
    for d in last:
        if d > 0: gains.append(d)
        else: losses.append(-d)
    avg_gain = sum(gains)/period
    avg_loss = sum(losses)/period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain/avg_loss
    return 100 - (100/(1+rs))

def vwap(candles: List[OHLCV]) -> Optional[float]:
    if not candles:
        return None
    pv = 0.0
    vv = 0.0
    for c in candles:
        tp = (c.h + c.l + c.c)/3.0
        w = c.v if not math.isnan(c.v) else 0.0
        pv += tp*w
        vv += w
    if vv <= 0:
        return None
    return pv/vv

def wick_score(last: OHLCV) -> float:
    # Returns 0..1 where 1 = nasty long wick / rejection
    body = abs(last.c - last.o)
    rng = max(last.h - last.l, 1e-12)
    upper = last.h - max(last.c, last.o)
    lower = min(last.c, last.o) - last.l
    # if mostly wick relative to range -> high score
    wick = upper + lower
    return min(1.0, max(0.0, wick / rng))

def momentum_fading(closes: List[float]) -> bool:
    if len(closes) < 6:
        return False
    # last 3 returns negative while prior 3 positive -> fading after push
    rets = [closes[i]/closes[i-1]-1.0 for i in range(1, len(closes))]
    last3 = sum(rets[-3:])
    prev3 = sum(rets[-6:-3])
    return prev3 > 0 and last3 < 0

def trend_strength(closes: List[float]) -> float:
    # simple slope of normalized price over last 20 points
    n = min(20, len(closes))
    if n < 5:
        return 0.0
    y = closes[-n:]
    x = list(range(n))
    x_mean = (n-1)/2
    y_mean = sum(y)/n
    num = sum((xi-x_mean)*(yi-y_mean) for xi, yi in zip(x, y))
    den = sum((xi-x_mean)**2 for xi in x) or 1.0
    slope = num/den
    return slope / (y_mean or 1.0)
