from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Any, Dict, List, Optional, Tuple
import asyncio
import math
import time

from .gate_client import GateClient
from .edge_store import EdgeStore
from .venue_compare import VenueComparator, canonical_asset, split_gate_pair
from .config import (


    DEEP_SCAN_LIMIT, QUOTE_CURRENCIES, MIN_QUOTE_VOL_24H, MAX_SPREAD_BPS,
    MIN_DEPTH_USD_1PCT, TEST_NOTIONAL_USD, MAX_SLIPPAGE_PCT,
    CANDLE_INTERVAL, CANDLE_LIMIT, RSI_PERIOD, MAX_RSI, VWAP_OVEREXT_PCT,
    REGIME_PAIR, REGIME_INTERVAL, REGIME_CANDLE_LIMIT, REGIME_RSI_RISKOFF,
    PASS_SCORE_THRESHOLD, EXCLUDE_BASES, MIN_ATR_4H_PCT,
    EDGE_HORIZON_MINUTES, EDGE_MIN_SAMPLES_SHOW, EDGE_SCORE_DECILES
)

import logging

logger = logging.getLogger("gate-pair-scanner")


from .indicators import parse_gate_candles, rsi, vwap, wick_score, momentum_fading, trend_strength, OHLCV



def interval_to_minutes(interval: str) -> int:
    s = (interval or "").strip().lower()
    if s.endswith("m"):
        return int(float(s[:-1]))
    if s.endswith("h"):
        return int(float(s[:-1]) * 60)
    if s.endswith("d"):
        return int(float(s[:-1]) * 1440)
    # fallback: 5m
    return 5

def atr_percent(candles: List["Candle"], n: int) -> Optional[float]:
    if not candles or len(candles) < 2:
        return None
    n = max(2, min(n, len(candles)))
    window = candles[-n:]
    trs = []
    prev_close = window[0].c
    for c in window[1:]:
        tr = max(c.h - c.l, abs(c.h - prev_close), abs(c.l - prev_close))
        trs.append(tr)
        prev_close = c.c
    if not trs:
        return None
    atr = sum(trs) / len(trs)
    denom = window[-1].c if window[-1].c else 0.0
    if denom <= 0:
        return None
    return (atr / denom) * 100.0

def _f(x: Any) -> float:
    try:
        return float(x)
    except Exception:
        return float("nan")


@dataclass
class PairResult:
    pair: str
    quote: str
    last: float
    bid: float
    ask: float
    spread_bps: float
    quote_vol_24h: float
    status: str  # PASS / DNT
    score: float
    reasons: List[str]
    details: Dict[str, Any]

    # Positive reasons shown on PASS rows (why this is a GO)
    pass_reasons: List[Dict[str, str]] = field(default_factory=list)

    # empirical Edge% columns (shown primarily on PASS rows)
    edge_up2_pct: Optional[float] = None
    edge_up5_pct: Optional[float] = None
    edge_n: Optional[int] = None
    edge_bucket: Optional[str] = None
    edge_ready: bool = False

    # venue comparison (cheapest exchange estimate)
    best_venue: Optional[str] = None
    best_venue_cost_bps: Optional[float] = None
    best_venue_detail: Optional[Dict[str, Any]] = None


class GateScanner:
    """
    Scans Gate spot tickers and deep-evaluates the top N by quote volume.
    Anything failing strict liquidity/behavior rules is marked DNT.
    PASS means: no DNT reasons and score >= PASS_SCORE_THRESHOLD.
    """
    def __init__(self, client: GateClient, store: Optional[EdgeStore] = None):
        self.client = client
        self.store = store
        self._last_snapshot: Optional[Dict[str, Any]] = None
        self._lock = asyncio.Lock()

    async def latest_snapshot(self) -> Optional[Dict[str, Any]]:
        async with self._lock:
            return self._last_snapshot

    # ------------------------ regime ------------------------

    async def _market_regime_riskoff(self) -> Tuple[bool, Dict[str, Any]]:
        """
        Regime filter driven by REGIME_PAIR (default BTC_USDT).
        Conservative: if BTC RSI is weak and trend is down, mark risk-off.
        """
        info: Dict[str, Any] = {}
        try:
            raw = await self.client.candlesticks(REGIME_PAIR, REGIME_INTERVAL, REGIME_CANDLE_LIMIT)
            candles = parse_gate_candles(raw)
            closes = [c.c for c in candles]
            r = rsi(closes, 14)
            ts = trend_strength(closes)
            info["pair"] = REGIME_PAIR
            info["interval"] = REGIME_INTERVAL
            info["rsi"] = r
            info["trend_strength"] = ts
            # risk-off if RSI below threshold AND trend negative
            riskoff = (r is not None and r < REGIME_RSI_RISKOFF) and (ts is not None and ts < 0)
            return riskoff, info
        except Exception as e:
            info["error"] = str(e)
            # fail-safe: if we can't compute regime, don't block the whole scan
            return False, info


    # ------------------------ PASS explanations ------------------------

    def _build_pass_reasons(
        self,
        *,
        regime_riskoff: bool,
        score: float,
        spread_bps: Optional[float],
        depth_usd: Optional[float],
        buy_slip_pct: Optional[float],
        sell_slip_pct: Optional[float],
        atr4h_pct: Optional[float],
        rsi: Optional[float],
        vwap_gap_pct: Optional[float],
        wick: Optional[float],
        momentum_fading: Optional[bool],
    ) -> List[Dict[str, str]]:
        """Return a short list of *positive* explanations for PASS rows.

        Notes:
        - This is deliberately not a 'prediction' explanation. It's: why execution + setup filters were satisfied.
        - We keep it concise (6–8 badges), with detailed tooltips.
        """
        out: List[Dict[str, str]] = []

        # 1) Market regime
        if not regime_riskoff:
            out.append({
                "short": "Regime OK",
                "tip": "Market regime filter is not risk-off. The scanner is not blocking long setups due to broad market weakness."
            })

        # 2) Score
        out.append({
            "short": f"Score {score:.1f}",
            "tip": "Overall execution/setup quality score. Higher generally means tighter spreads, better depth, lower slippage, and fewer 'chase' red flags."
        })

        # 3) Spread
        if spread_bps is not None and spread_bps >= 0:
            if spread_bps <= max(2.0, MAX_SPREAD_BPS * 0.25):
                out.append({
                    "short": f"Tight spread ({spread_bps:.1f} bps)",
                    "tip": "Good: tight bid/ask spread reduces friction on entry and exit. Wide spreads behave like a tax on every trade."
                })
            elif spread_bps <= MAX_SPREAD_BPS:
                out.append({
                    "short": f"Spread ok ({spread_bps:.1f} bps)",
                    "tip": "Acceptable: spread is below the fail threshold. Still a cost, but not extreme."
                })

        # 4) Depth
        if depth_usd is not None:
            if depth_usd >= MIN_DEPTH_USD_1PCT * 2.0:
                out.append({
                    "short": f"Strong depth (${depth_usd:,.0f})",
                    "tip": "Good: deep order book within ±1% of mid reduces slippage and manipulation risk."
                })
            elif depth_usd >= MIN_DEPTH_USD_1PCT:
                out.append({
                    "short": f"Depth ok (${depth_usd:,.0f})",
                    "tip": "Acceptable: depth meets the minimum threshold. Execution can still get worse if you size up."
                })

        # 5) Slippage
        if buy_slip_pct is not None or sell_slip_pct is not None:
            mx = max([v for v in [buy_slip_pct, sell_slip_pct] if v is not None], default=None)
            if mx is not None:
                if mx <= MAX_SLIPPAGE_PCT * 0.5:
                    out.append({
                        "short": f"Low slippage ({mx:.2f}%)",
                        "tip": "Good: estimated market-order slippage for the test notional is low, meaning the book can absorb reasonable size without big price impact."
                    })
                elif mx <= MAX_SLIPPAGE_PCT:
                    out.append({
                        "short": f"Slippage ok ({mx:.2f}%)",
                        "tip": "Acceptable: slippage is below the fail threshold for the test notional."
                    })

        # 6) Volatility / move potential
        if atr4h_pct is not None:
            if atr4h_pct >= max(MIN_ATR_4H_PCT, MIN_ATR_4H_PCT * 1.4):
                out.append({
                    "short": f"Volatile (ATR {atr4h_pct:.2f}%)",
                    "tip": "Good: 4h ATR% is comfortably above the minimum, so +2%/+5% targets are at least statistically plausible (not guaranteed)."
                })
            elif atr4h_pct >= MIN_ATR_4H_PCT:
                out.append({
                    "short": f"ATR ok ({atr4h_pct:.2f}%)",
                    "tip": "Acceptable: volatility meets the minimum required by the scanner."
                })

        # 7) Momentum / chase risk indicators (RSI + VWAP gap + wick + fading)
        if rsi is not None and rsi < (MAX_RSI - 2):
            out.append({
                "short": f"RSI ok ({rsi:.1f})",
                "tip": "Good: RSI is not in the scanner's overbought danger zone. Overbought RSI increases reversal/late-entry risk."
            })

        if vwap_gap_pct is not None and vwap_gap_pct < (VWAP_OVEREXT_PCT * 0.7):
            out.append({
                "short": f"VWAP gap ok ({vwap_gap_pct:.2f}%)",
                "tip": "Good: price is not excessively stretched above VWAP. Large positive VWAP gaps often mean you're buying late into an extension."
            })

        if wick is not None and wick < 0.55:
            out.append({
                "short": "No strong rejection wick",
                "tip": "Good: recent candles do not show a strong upper-wick rejection pattern (a common sign of distribution/failed breakouts)."
            })

        if momentum_fading is False:
            out.append({
                "short": "Momentum holding",
                "tip": "Good: momentum is not fading according to the scanner's heuristic. Fading momentum often precedes pullbacks or chop."
            })

        # Keep it readable
        return out[:8]
    # ------------------------ microstructure helpers ------------------------

    def _spread_bps(self, bid: float, ask: float) -> float:
        mid = (bid + ask) / 2 if (bid and ask) else float("nan")
        if not mid or mid == 0 or math.isnan(mid):
            return float("nan")
        return (ask - bid) / mid * 10000.0

    def _depth_usd_1pct(self, ob: Dict[str, Any], mid: float) -> Tuple[float, float]:
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        bid_depth = 0.0
        ask_depth = 0.0
        bid_floor = mid * (1 - 0.01)
        ask_cap = mid * (1 + 0.01)
        for p, a, *_ in bids:
            pf = _f(p); af = _f(a)
            if not math.isnan(pf) and not math.isnan(af) and pf >= bid_floor:
                bid_depth += pf * af
        for p, a, *_ in asks:
            pf = _f(p); af = _f(a)
            if not math.isnan(pf) and not math.isnan(af) and pf <= ask_cap:
                ask_depth += pf * af
        return bid_depth, ask_depth

    def _slippage_pct(self, ob: Dict[str, Any], side: str, notional_usd: float, mid: float) -> Optional[float]:
        """
        Estimate slippage vs mid for a market order of size `notional_usd` (treated as quote notional).
        Returns slippage as percentage (e.g. 0.45 means 0.45%).

        IMPORTANT: Gate order book amounts are base-asset sizes. We accumulate quote spent/received and base filled
        to compute an average executed price.
        """
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        levels = asks if side.lower() == "buy" else bids

        remaining_quote = float(notional_usd)
        quote_total = 0.0
        base_total = 0.0

        for p, a, *_ in levels:
            price = _f(p)
            amount_base = _f(a)
            if math.isnan(price) or math.isnan(amount_base) or price <= 0 or amount_base <= 0:
                continue

            level_quote = price * amount_base
            take_quote = min(remaining_quote, level_quote)
            if take_quote <= 0:
                continue

            base_fill = take_quote / price
            quote_total += take_quote
            base_total += base_fill
            remaining_quote -= take_quote

            if remaining_quote <= 1e-9:
                break

        # If we couldn't fill the notional (insufficient liquidity in top levels), return None.
        if base_total <= 0 or remaining_quote > 1e-6:
            return None

        avg_px = quote_total / base_total
        if not mid or mid <= 0 or math.isnan(avg_px):
            return None

        if side.lower() == "buy":
            slip = (avg_px / mid - 1.0) * 100.0
        else:
            slip = (1.0 - avg_px / mid) * 100.0

        return max(0.0, slip)

    def _liquidity_tier(self, spread_bps: float, depth_usd: float) -> str:
        # Simple tiering for bucketing (kept stable so bucket stats remain meaningful over time)
        if (not math.isnan(spread_bps)) and spread_bps <= 12 and depth_usd >= 120_000:
            return "A"
        if (not math.isnan(spread_bps)) and spread_bps <= 22 and depth_usd >= 60_000:
            return "B"
        return "C"

    # ------------------------ scoring ------------------------

    def _score(self, *,
               spread_bps: float,
               quote_vol: float,
               rsi_val: Optional[float],
               vwap_gap_pct: Optional[float],
               wick: Optional[float],
               fading: bool,
               buy_slip: Optional[float],
               sell_slip: Optional[float],
               regime_riskoff: bool) -> float:
        """
        0..100 quality score. Liquidity + execution dominates; indicators add penalties.
        IMPORTANT: This is NOT a probability.
        """
        s = 100.0

        # spread penalty
        if math.isnan(spread_bps):
            s -= 30
        else:
            s -= min(35.0, max(0.0, (spread_bps - 5) * 1.2))

        # slippage penalty
        for slip in (buy_slip, sell_slip):
            if slip is None:
                continue
            # beyond 0.5% gets punished hard
            s -= min(20.0, max(0.0, (slip - 0.25) * 22.0))

        # volume bonus (small)
        if quote_vol > 0:
            s += min(10.0, math.log10(max(quote_vol, 1.0)) * 1.4)

        # regime penalty
        if regime_riskoff:
            s -= 18.0

        # RSI penalty
        if rsi_val is not None:
            if rsi_val > 70:
                s -= min(18.0, (rsi_val - 70) * 1.8)

        # VWAP overextension penalty
        if vwap_gap_pct is not None and vwap_gap_pct > 0:
            s -= min(18.0, max(0.0, (vwap_gap_pct - 0.6) * 6.0))

        # wick / rejection
        if wick is not None and wick > 0.72:
            s -= min(15.0, (wick - 0.72) * 40.0)

        # momentum fading
        if fading:
            s -= 12.0

        return max(0.0, min(100.0, s))

    # ------------------------ edge bucketing & evaluation ------------------------

    def _bucket_key(self, *, regime_riskoff: bool, score: float, spread_bps: float, depth_usd: float) -> str:
        regime = "RISK_OFF" if regime_riskoff else "RISK_ON"
        # score decile 0-9
        d = int(max(0, min(EDGE_SCORE_DECILES - 1, int(score // (100 / EDGE_SCORE_DECILES)))))
        tier = self._liquidity_tier(spread_bps, depth_usd)
        return f"{regime}|D{d}|L{tier}"

    async def edge_evaluate_due(self, batch: int = 40) -> Dict[str, Any]:
        """
        Evaluate matured PASS events and update bucket stats.
        Uses candle close nearest to due time (preferred) falling back to last price.
        """
        if self.store is None:
            return {"evaluated": 0, "store": "disabled"}

        now_ts = int(time.time())
        # fetch due events in a thread to avoid blocking the event loop
        due = await asyncio.to_thread(self.store.fetch_due_events, now_ts, batch)
        if not due:
            return {"evaluated": 0}

        evaluated = 0
        for ev in due:
            try:
                end_price = await self._price_near_ts(ev["pair"], ev["ts_due"])
                start_price = float(ev["start_price"])
                if not start_price or start_price <= 0 or end_price <= 0:
                    # mark as evaluated but do not update stats (bad data)
                    await asyncio.to_thread(self.store.mark_event_evaluated, ev["id"], end_price, 0.0, 0, 0)
                    continue
                ret = end_price / start_price - 1.0
                win2 = 1 if ret >= 0.02 else 0
                win5 = 1 if ret >= 0.05 else 0

                await asyncio.to_thread(self.store.mark_event_evaluated, ev["id"], end_price, ret, win2, win5)
                await asyncio.to_thread(self.store.upsert_bucket_increment, ev["bucket"], win2, win5)
                evaluated += 1
            except Exception:
                # don't block future evaluations
                continue

        return {"evaluated": evaluated}

    async def _price_near_ts(self, pair: str, ts_due: int) -> float:
        """
        Get the 1m candle close nearest the due timestamp (within a small window).
        Falls back to current ticker last if needed.
        """
        # pull a small window around due time (±2 minutes)
        from_ts = int(ts_due - 120)
        to_ts = int(ts_due + 120)
        try:
            raw = await self.client.candlesticks(pair, "1m", 10, from_ts=from_ts, to_ts=to_ts)
            candles = parse_gate_candles(raw)
            if candles:
                # choose candle closest in time
                best = min(candles, key=lambda c: abs(c.t - ts_due))
                if best and best.c and best.c > 0:
                    return float(best.c)
        except Exception:
            pass

        # fallback: ticker
        try:
            t = await self.client.spot_tickers(pair)
            if t and isinstance(t, list):
                last = _f(t[0].get("last") or 0.0)
                if last and not math.isnan(last):
                    return float(last)
        except Exception:
            pass
        return 0.0

    # ------------------------ main scan ------------------------

    async def scan_once(self) -> Dict[str, Any]:
        started = time.time()
        try:

            # regime
            regime_riskoff, regime_info = await self._market_regime_riskoff()

            # tickers
            tickers = await self.client.spot_tickers()
            universe: List[Dict[str, Any]] = []
            for t in tickers:
                pair = (t.get("currency_pair") or "").upper()
                if "_" not in pair:
                    continue
                base, quote = pair.split("_", 1)
                if base.upper() in EXCLUDE_BASES:
                    continue
                if quote.upper() not in QUOTE_CURRENCIES:
                    continue
                quote_vol = _f(t.get("quote_volume") or t.get("quote_volume_24h") or 0.0)
                if quote_vol < MIN_QUOTE_VOL_24H:
                    continue
                bid = _f(t.get("highest_bid") or 0.0)
                ask = _f(t.get("lowest_ask") or 0.0)
                last = _f(t.get("last") or 0.0)
                spread_bps = self._spread_bps(bid, ask) if bid and ask else float("nan")
                universe.append({
                    "pair": pair, "base": base, "quote": quote.upper(),
                    "quote_vol": quote_vol, "bid": bid, "ask": ask, "last": last,
                    "spread_bps": spread_bps
                })

            universe.sort(key=lambda x: x["quote_vol"], reverse=True)
            deep = universe[:DEEP_SCAN_LIMIT]

            async def analyze(item: Dict[str, Any]) -> PairResult:
                pair = item["pair"]
                quote = item["quote"]
                last = float(item["last"] or 0.0)
                bid = float(item["bid"] or 0.0)
                ask = float(item["ask"] or 0.0)
                spread_bps = float(item["spread_bps"]) if item["spread_bps"] is not None else float("nan")
                quote_vol = float(item["quote_vol"])

                reasons: List[str] = []
                details: Dict[str, Any] = {}

                # order book
                buy_slip = None
                sell_slip = None
                bid_depth = 0.0
                ask_depth = 0.0
                depth_min = 0.0
                try:
                    ob = await self.client.order_book(pair, limit=50)
                    mid = (bid + ask) / 2 if bid and ask else last
                    if mid and mid > 0:
                        bid_depth, ask_depth = self._depth_usd_1pct(ob, mid)
                        depth_min = min(bid_depth, ask_depth)
                        details["bid_depth_1pct"] = round(bid_depth, 2)
                        details["ask_depth_1pct"] = round(ask_depth, 2)
                        buy_slip = self._slippage_pct(ob, "buy", TEST_NOTIONAL_USD, mid)
                        sell_slip = self._slippage_pct(ob, "sell", TEST_NOTIONAL_USD, mid)
                        details["buy_slip_pct"] = None if buy_slip is None else round(buy_slip, 3)
                        details["sell_slip_pct"] = None if sell_slip is None else round(sell_slip, 3)
                    else:
                        reasons.append("No mid price")
                except Exception as e:
                    reasons.append("Order book error")

                # hard liquidity gates
                if not math.isnan(spread_bps) and spread_bps > MAX_SPREAD_BPS:
                    reasons.append(f"Spread too wide ({spread_bps:.1f} bps)")
                if depth_min and depth_min < MIN_DEPTH_USD_1PCT:
                    reasons.append(f"Thin depth (±1%) (${depth_min:,.0f})")
                if buy_slip is not None and buy_slip > MAX_SLIPPAGE_PCT:
                    reasons.append(f"High buy slippage ({buy_slip:.2f}%)")
                if sell_slip is not None and sell_slip > MAX_SLIPPAGE_PCT:
                    reasons.append(f"High sell slippage ({sell_slip:.2f}%)")

                # candles / indicators
                rsi_val = None
                vwap_gap_pct = None
                wick = None
                fading = False
                try:
                    raw = await self.client.candlesticks(pair, CANDLE_INTERVAL, CANDLE_LIMIT)
                    candles = parse_gate_candles(raw)
                    if candles and len(candles) >= max(20, RSI_PERIOD + 2):
                        closes = [c.c for c in candles]
                        rsi_val = rsi(closes, RSI_PERIOD)
                        details["rsi"] = None if rsi_val is None else round(rsi_val, 2)

                        vw = vwap(candles[-min(len(candles), 80):])
                        if vw:
                            vwap_gap_pct = (closes[-1] - vw) / vw * 100.0
                            details["vwap"] = round(vw, 8)
                            details["vwap_gap_pct"] = round(vwap_gap_pct, 3)
                            if vwap_gap_pct > VWAP_OVEREXT_PCT:
                                reasons.append(f"Overextended vs VWAP ({vwap_gap_pct:.2f}%)")

                        if rsi_val is not None and rsi_val > MAX_RSI:
                            reasons.append(f"Overbought RSI ({rsi_val:.1f})")

                        wick = wick_score(candles[-1])
                        details["wick"] = round(wick, 3)
                        if wick > 0.72:
                            reasons.append("Rejection wick")

                        fading = momentum_fading(closes)
                        details["momentum_fading"] = bool(fading)
                        if fading:
                            reasons.append("Momentum fading")

                        interval_min = interval_to_minutes(CANDLE_INTERVAL)
                        horizon_candles = max(8, int(EDGE_HORIZON_MINUTES / max(1, interval_min)))
                        atr4h = atr_percent(candles, horizon_candles)
                        if atr4h is not None:
                            details["atr4h_pct"] = round(atr4h, 3)
                            if atr4h < MIN_ATR_4H_PCT:
                                reasons.append(f"Low volatility (4h ATR {atr4h:.2f}%)")

                        ts = trend_strength(closes)
                        details["trend_strength"] = None if ts is None else round(ts, 3)
                    else:
                        reasons.append("Insufficient candles")
                except Exception:
                    reasons.append("Candle error")

                # regime gate
                if regime_riskoff:
                    reasons.append("Risk-off regime")

                # score (quality)
                score = self._score(
                    spread_bps=spread_bps,
                    quote_vol=quote_vol,
                    rsi_val=rsi_val,
                    vwap_gap_pct=vwap_gap_pct,
                    wick=wick,
                    fading=fading,
                    buy_slip=buy_slip,
                    sell_slip=sell_slip,
                    regime_riskoff=regime_riskoff,
                )

                status = "PASS" if (len(reasons) == 0 and score >= PASS_SCORE_THRESHOLD) else "DNT"
                if status == "DNT" and len(reasons) == 0:
                    reasons.append("Score below threshold")

                # Positive/Good factors (shown for both PASS and DNT rows)
                pass_reasons: List[Dict[str, str]] = self._build_pass_reasons(
                        regime_riskoff=regime_riskoff,
                        score=score,
                        spread_bps=None if math.isnan(spread_bps) else float(spread_bps),
                        depth_usd=None if depth_min is None else float(depth_min),
                        buy_slip_pct=buy_slip if buy_slip is not None else None,
                        sell_slip_pct=sell_slip if sell_slip is not None else None,
                        atr4h_pct=details.get("atr4h_pct"),
                        rsi=details.get("rsi"),
                        vwap_gap_pct=details.get("vwap_gap_pct"),
                        wick=details.get("wick"),
                        momentum_fading=details.get("momentum_fading"),
                    )

                # Edge% (only meaningful on PASS rows)
                edge_up2 = None
                edge_up5 = None
                edge_n = None
                edge_bucket = None
                edge_ready = False
                if self.store is not None and status == "PASS":
                    bucket = self._bucket_key(regime_riskoff=regime_riskoff, score=score, spread_bps=spread_bps, depth_usd=depth_min)
                    st = await asyncio.to_thread(self.store.get_bucket_stats, bucket)
                    edge_bucket = bucket
                    edge_n = st.total
                    # Always compute smoothed; show only when we have enough samples
                    edge_up2 = st.prob2() * 100.0
                    edge_up5 = st.prob5() * 100.0
                    edge_ready = (st.total >= EDGE_MIN_SAMPLES_SHOW)

                return PairResult(
                    pair=pair,
                    quote=quote,
                    last=last,
                    bid=bid,
                    ask=ask,
                    spread_bps=spread_bps if not math.isnan(spread_bps) else -1.0,
                    quote_vol_24h=quote_vol,
                    status=status,
                    score=round(score, 1),
                    reasons=reasons,
                    details=details,
                    pass_reasons=pass_reasons,
                    edge_up2_pct=None if edge_up2 is None else round(edge_up2, 1),
                    edge_up5_pct=None if edge_up5 is None else round(edge_up5, 1),
                    edge_n=edge_n,
                    edge_bucket=edge_bucket,
                    edge_ready=edge_ready,
                )

            # analyze concurrently
            results: List[PairResult] = []
            tasks = [asyncio.create_task(analyze(item)) for item in deep]
            for t in asyncio.as_completed(tasks):
                results.append(await t)

            # include "summary-only" DNT list for everything we didn't deep-scan
            deep_pairs = set(r.pair for r in results)
            for item in universe[DEEP_SCAN_LIMIT:]:
                pair = item["pair"]
                if pair in deep_pairs:
                    continue
                results.append(PairResult(
                    pair=pair,
                    quote=item["quote"],
                    last=item["last"],
                    bid=item["bid"],
                    ask=item["ask"],
                    spread_bps=item["spread_bps"] if not math.isnan(item["spread_bps"]) else -1.0,
                    quote_vol_24h=item["quote_vol"],
                    status="DNT",
                    score=0.0,
                    reasons=["Not deep-scanned (conservative)"],
                    details={},
                    edge_up2_pct=None,
                    edge_up5_pct=None,
                    edge_n=None,
                    edge_bucket=None,
                    edge_ready=False,
                ))

            # record PASS events for empirical Edge%
            if self.store is not None:
                ts_start = int(time.time())
                ts_due = ts_start + EDGE_HORIZON_MINUTES * 60
                rows = []
                for r in results:
                    if r.status != "PASS":
                        continue
                    # only record if we have bucket
                    if r.edge_bucket:
                        rows.append((ts_start, r.pair, r.edge_bucket, float(r.last), ts_due))
                if rows:
                    await asyncio.to_thread(self.store.record_events, rows)

            # sort: PASS first by score, then DNT by volume
            results.sort(key=lambda r: (r.status != "PASS", -r.score, -r.quote_vol_24h))


            # compare venues (estimated cheapest exchange for this pair)
            try:
                vc = VenueComparator()
                wanted = set()
                for r0 in results:
                    b0, q0 = split_gate_pair(r0.pair)
                    b0 = canonical_asset(b0)
                    q_pref = q0 or (r0.quote or "")
                    quotes = []
                    if q_pref:
                        quotes.append(canonical_asset(q_pref))
                    for qq in getattr(vc, "alt_quotes", []):
                        qqc = canonical_asset(qq)
                        if qqc and qqc not in quotes:
                            quotes.append(qqc)
                    for qqc in quotes:
                        wanted.add((b0, qqc))
                other_books = await vc.fetch_all(wanted=wanted)
                for r in results:
                    info = vc.best_for_pair(r.pair, r.bid, r.ask, r.quote, other_books)
                    if info:
                        r.best_venue = info.get("best_venue")
                        r.best_venue_cost_bps = info.get("best_cost_bps")
                        r.best_venue_detail = info
                await vc.aclose()
            except Exception:
                pass
            snapshot = {
                "generated_at": time.time(),
                "duration_s": round(time.time() - started, 2),
                "regime": {"risk_off": regime_riskoff, **regime_info},
                "counts": {
                    "tickers_total": len(tickers),
                    "universe_filtered": len(universe),
                    "deep_scanned": len(deep),
                    "results_total": len(results),
                    "pass": sum(1 for r in results if r.status == "PASS"),
                    "dnt": sum(1 for r in results if r.status == "DNT"),
                },
                "edge": {
                    "horizon_minutes": EDGE_HORIZON_MINUTES,
                    "min_samples_show": EDGE_MIN_SAMPLES_SHOW,
                },
                "results": [asdict(r) for r in results],
            }

            async with self._lock:
                self._last_snapshot = snapshot
            return snapshot
        except Exception as e:
            logger.exception('scan_once failed')
            snapshot = {
                'generated_at': time.time(),
                'duration_s': round(time.time() - started, 2),
                'error': f"{type(e).__name__}: {e}",
                'regime': {'risk_off': None},
                'counts': {
                    'tickers_total': 0, 'universe_filtered': 0, 'deep_scanned': 0, 'results_total': 0, 'pass': 0, 'dnt': 0
                },
                'edge': {
                    'horizon_minutes': EDGE_HORIZON_MINUTES,
                    'min_samples_show': EDGE_MIN_SAMPLES_SHOW,
                },
                'results': [],
            }
            async with self._lock:
                self._last_snapshot = snapshot
            return snapshot
