from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
import asyncio
import math

import httpx

from .config import (
    VENUE_COMPARE_ENABLED, VENUES, VENUE_ALLOW_ALT_QUOTES, VENUE_ALT_QUOTES,
    BINANCE_BASE_URL, OKX_BASE_URL, BYBIT_BASE_URL, KRAKEN_BASE_URL,
    GATE_TAKER_FEE_BPS, BINANCE_TAKER_FEE_BPS, OKX_TAKER_FEE_BPS, BYBIT_TAKER_FEE_BPS, KRAKEN_TAKER_FEE_BPS
)


def _f(x: Any) -> float:
    try:
        return float(x)
    except Exception:
        return 0.0


def canonical_asset(sym: str) -> str:
    s = (sym or "").upper().strip()
    # common cross-exchange aliases
    alias = {
        "XBT": "BTC",
        "XXBT": "BTC",
        "XDG": "DOGE",
        "XXDG": "DOGE",
        "BCHABC": "BCH",
    }
    return alias.get(s, s)


def split_gate_pair(pair: str) -> Tuple[str, str]:
    p = (pair or "").upper()
    if "_" not in p:
        return p, ""
    base, quote = p.split("_", 1)
    return base, quote


def spread_bps(bid: float, ask: float) -> float:
    if bid <= 0 or ask <= 0:
        return 0.0
    mid = (bid + ask) / 2.0
    if mid <= 0:
        return 0.0
    return (ask - bid) / mid * 10000.0


@dataclass
class VenueCost:
    venue: str
    symbol: str
    quote: str
    bid: float
    ask: float
    spread_bps: float
    taker_fee_bps: float
    total_cost_bps: float


class VenueComparator:
    """Fetches best bid/ask from multiple venues (public endpoints) and estimates all-in cost.
    All-in cost heuristic: spread_bps + 2 * taker_fee_bps.
    """
    def __init__(self) -> None:
        self.enabled = VENUE_COMPARE_ENABLED
        self.venues = list(VENUES)
        self.allow_alt_quotes = VENUE_ALLOW_ALT_QUOTES
        self.alt_quotes = list(VENUE_ALT_QUOTES)
        self._client = httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "gate-pair-scanner/1.3"})
        self._kraken_pairmap: Optional[Dict[Tuple[str, str], str]] = None  # (base,quote)->altname

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        except Exception:
            pass

    def _quotes_to_try(self, gate_quote: str) -> List[str]:
        q = (gate_quote or "").upper()
        if not self.allow_alt_quotes:
            return [q] if q else []
        # prefer gate quote first, then other stable quotes
        out = []
        if q:
            out.append(q)
        for qq in self.alt_quotes:
            if qq and qq not in out:
                out.append(qq)
        return out

    def _fee_bps(self, venue: str) -> float:
        v = venue.lower()
        if v == "gate":
            return GATE_TAKER_FEE_BPS
        if v == "binance":
            return BINANCE_TAKER_FEE_BPS
        if v == "okx":
            return OKX_TAKER_FEE_BPS
        if v == "bybit":
            return BYBIT_TAKER_FEE_BPS
        if v == "kraken":
            return KRAKEN_TAKER_FEE_BPS
        return 0.0

    # ------------------------ fetchers ------------------------

    async def _fetch_binance(self) -> Dict[Tuple[str, str], Tuple[str, float, float]]:
        # returns (base,quote)->(symbol,bid,ask)
        url = f"{BINANCE_BASE_URL}/api/v3/ticker/bookTicker"
        r = await self._client.get(url)
        r.raise_for_status()
        data = r.json()
        out: Dict[Tuple[str, str], Tuple[str, float, float]] = {}
        if not isinstance(data, list):
            return out
        # determine quotes we care about to parse suffix
        quotes = sorted({q.upper() for q in self.alt_quotes}, key=len, reverse=True)
        for it in data:
            sym = (it.get("symbol") or "").upper()
            if not sym:
                continue
            qmatch = None
            for q in quotes:
                if sym.endswith(q) and len(sym) > len(q):
                    qmatch = q
                    break
            if not qmatch:
                continue
            base = canonical_asset(sym[:-len(qmatch)])
            quote = canonical_asset(qmatch)
            bid = _f(it.get("bidPrice"))
            ask = _f(it.get("askPrice"))
            if bid > 0 and ask > 0:
                out[(base, quote)] = (sym, bid, ask)
        return out

    async def _fetch_okx(self) -> Dict[Tuple[str, str], Tuple[str, float, float]]:
        # returns (base,quote)->(instId,bid,ask)
        url = f"{OKX_BASE_URL}/api/v5/market/tickers"
        r = await self._client.get(url, params={"instType": "SPOT"})
        r.raise_for_status()
        j = r.json()
        out: Dict[Tuple[str, str], Tuple[str, float, float]] = {}
        data = (j or {}).get("data") if isinstance(j, dict) else None
        if not isinstance(data, list):
            return out
        for it in data:
            inst = (it.get("instId") or "").upper()
            if "-" not in inst:
                continue
            base, quote = inst.split("-", 1)
            base = canonical_asset(base)
            quote = canonical_asset(quote)
            if quote not in {q.upper() for q in self.alt_quotes}:
                continue
            bid = _f(it.get("bidPx"))
            ask = _f(it.get("askPx"))
            if bid > 0 and ask > 0:
                out[(base, quote)] = (inst, bid, ask)
        return out

    async def _fetch_bybit(self) -> Dict[Tuple[str, str], Tuple[str, float, float]]:
        # returns (base,quote)->(symbol,bid,ask)
        url = f"{BYBIT_BASE_URL}/v5/market/tickers"
        r = await self._client.get(url, params={"category": "spot"})
        r.raise_for_status()
        j = r.json()
        out: Dict[Tuple[str, str], Tuple[str, float, float]] = {}
        result = (j or {}).get("result") if isinstance(j, dict) else None
        lst = (result or {}).get("list") if isinstance(result, dict) else None
        if not isinstance(lst, list):
            return out
        quotes = sorted({q.upper() for q in self.alt_quotes}, key=len, reverse=True)
        for it in lst:
            sym = (it.get("symbol") or "").upper()
            if not sym:
                continue
            qmatch = None
            for q in quotes:
                if sym.endswith(q) and len(sym) > len(q):
                    qmatch = q
                    break
            if not qmatch:
                continue
            base = canonical_asset(sym[:-len(qmatch)])
            quote = canonical_asset(qmatch)
            bid = _f(it.get("bid1Price"))
            ask = _f(it.get("ask1Price"))
            if bid > 0 and ask > 0:
                out[(base, quote)] = (sym, bid, ask)
        return out

    async def _ensure_kraken_pairmap(self) -> Dict[Tuple[str, str], str]:
        if self._kraken_pairmap is not None:
            return self._kraken_pairmap
        url = f"{KRAKEN_BASE_URL}/0/public/AssetPairs"
        r = await self._client.get(url)
        r.raise_for_status()
        j = r.json()
        res = (j or {}).get("result") if isinstance(j, dict) else None
        out: Dict[Tuple[str, str], str] = {}
        if isinstance(res, dict):
            for _, v in res.items():
                ws = (v.get("wsname") or "")
                alt = (v.get("altname") or "")
                if not ws or "/" not in ws or not alt:
                    continue
                b, q = ws.split("/", 1)
                b = canonical_asset(b)
                q = canonical_asset(q)
                if q not in {qq.upper() for qq in self.alt_quotes}:
                    continue
                out[(b, q)] = alt.upper()
        self._kraken_pairmap = out
        return out

    async def _fetch_kraken(self, wanted: Optional[set[Tuple[str,str]]] = None) -> Dict[Tuple[str, str], Tuple[str, float, float]]:
        # Kraken ticker supports batching: ?pair=ALT1,ALT2,...
        pairmap = await self._ensure_kraken_pairmap()
        if not pairmap:
            return {}
        # We'll fetch tickers in chunks to avoid URL length limits.
        if wanted:
            altnames = sorted({pairmap[k] for k in wanted if k in pairmap})
        else:
            altnames = sorted(set(pairmap.values()))
        out: Dict[Tuple[str, str], Tuple[str, float, float]] = {}
        chunk = 80
        for i in range(0, len(altnames), chunk):
            sub = altnames[i:i+chunk]
            url = f"{KRAKEN_BASE_URL}/0/public/Ticker"
            r = await self._client.get(url, params={"pair": ",".join(sub)})
            r.raise_for_status()
            j = r.json()
            res = (j or {}).get("result") if isinstance(j, dict) else None
            if not isinstance(res, dict):
                continue
            # reverse lookup: altname -> (base,quote)
            rev = {alt: k for k, alt in pairmap.items()}
            for alt, tv in res.items():
                key = rev.get(alt.upper())
                if not key:
                    continue
                ask = _f(((tv or {}).get("a") or [0])[0])
                bid = _f(((tv or {}).get("b") or [0])[0])
                if bid > 0 and ask > 0:
                    out[key] = (alt.upper(), bid, ask)
        return out

    async def fetch_all(self, wanted: Optional[set[Tuple[str,str]]] = None) -> Dict[str, Dict[Tuple[str, str], Tuple[str, float, float]]]:
        if not self.enabled:
            return {}
        tasks = []
        venues = []
        if "binance" in self.venues:
            venues.append("binance"); tasks.append(self._fetch_binance())
        if "okx" in self.venues:
            venues.append("okx"); tasks.append(self._fetch_okx())
        if "bybit" in self.venues:
            venues.append("bybit"); tasks.append(self._fetch_bybit())
        if "kraken" in self.venues:
            venues.append("kraken"); tasks.append(self._fetch_kraken(wanted=wanted))
        if not tasks:
            return {}
        results = await asyncio.gather(*tasks, return_exceptions=True)
        out: Dict[str, Dict[Tuple[str,str], Tuple[str,float,float]]] = {}
        for v, res in zip(venues, results):
            if isinstance(res, Exception):
                continue
            out[v] = res
        return out

    def best_for_pair(self, pair: str, gate_bid: float, gate_ask: float, gate_quote: str,
                      other: Dict[str, Dict[Tuple[str,str], Tuple[str,float,float]]]) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        base, quote = split_gate_pair(pair)
        base_c = canonical_asset(base)
        quote_pref = quote or gate_quote or ""
        quotes_to_try = self._quotes_to_try(quote_pref)
        candidates: List[VenueCost] = []

        # Always include Gate as an option
        gbid, gask = gate_bid, gate_ask
        if gbid > 0 and gask > 0:
            sb = spread_bps(gbid, gask)
            fee = self._fee_bps("gate")
            candidates.append(VenueCost(
                venue="Gate",
                symbol=pair,
                quote=quote,
                bid=gbid,
                ask=gask,
                spread_bps=sb,
                taker_fee_bps=fee,
                total_cost_bps=sb + 2*fee
            ))

        # Other venues
        for venue, mp in other.items():
            fee = self._fee_bps(venue)
            for q in quotes_to_try:
                key = (base_c, canonical_asset(q))
                if key not in mp:
                    continue
                sym, bid, ask = mp[key]
                sb = spread_bps(bid, ask)
                candidates.append(VenueCost(
                    venue=venue.capitalize() if venue != "okx" else "OKX",
                    symbol=sym,
                    quote=q,
                    bid=bid,
                    ask=ask,
                    spread_bps=sb,
                    taker_fee_bps=fee,
                    total_cost_bps=sb + 2*fee
                ))
                break

        if not candidates:
            return None
        best = min(candidates, key=lambda c: c.total_cost_bps if c.total_cost_bps > 0 else math.inf)
        # Prepare a compact JSON-friendly payload for UI tooltips
        return {
            "best_venue": best.venue,
            "best_symbol": best.symbol,
            "best_cost_bps": round(best.total_cost_bps, 2),
            "components": [
                {
                    "venue": c.venue,
                    "symbol": c.symbol,
                    "quote": c.quote,
                    "spread_bps": round(c.spread_bps, 2),
                    "taker_fee_bps": round(c.taker_fee_bps, 2),
                    "total_cost_bps": round(c.total_cost_bps, 2),
                }
                for c in sorted(candidates, key=lambda c: c.total_cost_bps)
            ],
            "note": "Est. round-trip cost = spread + 2×taker_fee (bps). Fees are defaults; set *_TAKER_FEE_BPS env vars for your tier.",
        }
