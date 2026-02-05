from __future__ import annotations

import asyncio
import logging
import json
import os
from typing import Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .gate_client import GateClient
from .edge_store import EdgeStore
from .scanner import GateScanner
from .config import (
    SCAN_INTERVAL_S,
    EDGE_EVAL_INTERVAL_S,
    EDGE_DB_PATH,
    EDGE_HORIZON_MINUTES,
    EDGE_MIN_SAMPLES_SHOW,
    DEEP_SCAN_LIMIT,
    QUOTE_CURRENCIES,
    MIN_QUOTE_VOL_24H,
    EXCLUDE_BASES,
    MIN_ATR_4H_PCT,
    PASS_SCORE_THRESHOLD,
    MAX_SPREAD_BPS,
    MIN_DEPTH_USD_1PCT,
    TEST_NOTIONAL_USD,
    MAX_SLIPPAGE_PCT,
    MAX_RSI,
    VWAP_OVEREXT_PCT,
    CANDLE_INTERVAL,
    VENUE_COMPARE_ENABLED,
    VENUES,
    VENUE_ALLOW_ALT_QUOTES,
    VENUE_ALT_QUOTES,
    GATE_TAKER_FEE_BPS,
    BINANCE_TAKER_FEE_BPS,
    OKX_TAKER_FEE_BPS,
    BYBIT_TAKER_FEE_BPS,
    KRAKEN_TAKER_FEE_BPS,
)


APP_VERSION = "1.3.8"
STARTUP_WARNINGS: list[str] = []


app = FastAPI(title="Gate Pair Scanner", version=APP_VERSION)


@app.get("/favicon.ico")
def favicon():
    # Avoid noisy 404s in logs; browsers request this automatically
    return Response(status_code=204)

# Static + templates
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

logger = logging.getLogger('gate-app')

client: Optional[GateClient] = None
store: Optional[EdgeStore] = None
scanner: Optional[GateScanner] = None
scan_task: Optional[asyncio.Task] = None
edge_task: Optional[asyncio.Task] = None


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.head("/")
async def head_ok():
    # Render health-check uses HEAD /
    return PlainTextResponse("ok")


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/api/config")
async def api_config():
    return {"version": APP_VERSION, "warnings": STARTUP_WARNINGS, 
        "scan_interval_s": SCAN_INTERVAL_S,
        "edge_eval_interval_s": EDGE_EVAL_INTERVAL_S,
        "edge_db_path": EDGE_DB_PATH,
        "edge_horizon_minutes": EDGE_HORIZON_MINUTES,
        "edge_min_samples_show": EDGE_MIN_SAMPLES_SHOW,
        "deep_scan_limit": DEEP_SCAN_LIMIT,
        "quote_currencies": QUOTE_CURRENCIES,
        "exclude_bases": EXCLUDE_BASES,
        "min_atr_4h_pct": MIN_ATR_4H_PCT,
        "min_quote_vol_24h": MIN_QUOTE_VOL_24H,
        "pass_score_threshold": PASS_SCORE_THRESHOLD,
        "max_spread_bps": MAX_SPREAD_BPS,
        "min_depth_usd_1pct": MIN_DEPTH_USD_1PCT,
        "test_notional_usd": TEST_NOTIONAL_USD,
        "max_slippage_pct": MAX_SLIPPAGE_PCT,
        "max_rsi": MAX_RSI,
        "vwap_overext_pct": VWAP_OVEREXT_PCT,
    "candle_interval": CANDLE_INTERVAL,
    "venue_compare": {
        "enabled": VENUE_COMPARE_ENABLED,
        "venues": VENUES,
        "allow_alt_quotes": VENUE_ALLOW_ALT_QUOTES,
        "alt_quotes": VENUE_ALT_QUOTES,
        "fees_bps": {
            "gate": GATE_TAKER_FEE_BPS,
            "binance": BINANCE_TAKER_FEE_BPS,
            "okx": OKX_TAKER_FEE_BPS,
            "bybit": BYBIT_TAKER_FEE_BPS,
            "kraken": KRAKEN_TAKER_FEE_BPS,
        },
    },
}


@app.get("/api/version")
async def api_version():
    return {"version": APP_VERSION, "warnings": STARTUP_WARNINGS}


@app.get("/api/snapshot")
async def api_snapshot():
    if scanner is None:
        return JSONResponse({"status": "starting"}, status_code=202)
    snap = await scanner.latest_snapshot()
    if not snap:
        return JSONResponse({"status": "warming"}, status_code=202)
    return snap


@app.post("/api/scan")
async def api_scan():
    # Triggers a scan now; returns an error message if something goes wrong.
    if scanner is None:
        return JSONResponse({"status": "starting"}, status_code=202)
    snap = await scanner.scan_once()
    if isinstance(snap, dict) and snap.get("error"):
        return JSONResponse({"status": "error", "error": snap.get("error")}, status_code=200)
    return {"status": "ok", "generated_at": snap.get("generated_at")}

@app.websocket("/ws/scan")
async def ws_scan(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            if scanner is None:
                await ws.send_text(json.dumps({"status": "starting"}))
                await asyncio.sleep(1.0)
                continue
            snap = await scanner.latest_snapshot()
            if snap:
                await ws.send_text(json.dumps(snap))
            else:
                await ws.send_text(json.dumps({"status": "warming"}))
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return


async def _scan_loop():
    assert scanner is not None
    while True:
        try:
            await scanner.scan_once()
        except Exception:
            # don't crash on transient API issues
            pass
        await asyncio.sleep(SCAN_INTERVAL_S)


async def _edge_loop():
    assert scanner is not None
    while True:
        try:
            fn = getattr(scanner, "edge_evaluate_due", None)
            if fn is None:
                # Mixed-version deploy; disable quietly.
                await asyncio.sleep(EDGE_EVAL_INTERVAL_S)
                continue
            await fn()
        except Exception:
            logger.exception('edge loop error')
        await asyncio.sleep(EDGE_EVAL_INTERVAL_S)


@app.on_event("startup")
async def on_startup():
    global client, store, scanner, scan_task, edge_task

    client = GateClient()

    # Edge store is optional; if DB path is not writable, we disable it gracefully.
    store = None
    try:
        store = EdgeStore(EDGE_DB_PATH)
    except Exception:
        store = None

    scanner = GateScanner(client, store=store)

    scan_task = asyncio.create_task(_scan_loop())
    edge_task = None
    if store is None:
        STARTUP_WARNINGS.append('Edge learning disabled (edge DB unavailable).')
    elif getattr(scanner, 'edge_evaluate_due', None) is None:
        STARTUP_WARNINGS.append('Edge learning disabled (mixed-version deploy: scanner missing edge methods). Re-upload the full zip.')
    else:
        edge_task = asyncio.create_task(_edge_loop())


@app.on_event("shutdown")
async def on_shutdown():
    global client, store, scan_task, edge_task

    for t in (scan_task, edge_task):
        if t:
            t.cancel()

    if store:
        try:
            store.close()
        except Exception:
            pass

    if client:
        await client.close()
