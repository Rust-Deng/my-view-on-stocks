"""My View on Stocks - FastAPI app serving the API and the dashboard page."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import data, events, scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
MAX_SYMBOLS = 30

_pool = ThreadPoolExecutor(max_workers=4)


@asynccontextmanager
async def lifespan(_: FastAPI):
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="My View on Stocks", lifespan=lifespan)


def _check_range(rng: str) -> str:
    if rng not in data.RANGES:
        raise HTTPException(400, f"range must be one of {', '.join(data.RANGES)}")
    return rng


def _quote_or_error(symbol: str) -> dict:
    data.touch(symbol)
    try:
        return data.get_quote(symbol)
    except Exception as e:
        return {"symbol": symbol, "error": str(e) or type(e).__name__}


@app.get("/api/quote")
async def quote(symbols: str = Query(..., description="Comma separated tickers")):
    syms = list(dict.fromkeys(data.normalize(s) for s in symbols.split(",") if s.strip()))[:MAX_SYMBOLS]
    if not syms:
        raise HTTPException(400, "symbols is required")
    results = await run_in_threadpool(lambda: list(_pool.map(_quote_or_error, syms)))
    return {"quotes": results, "marketState": data.market_state(), "updated": int(time.time() * 1000)}


@app.get("/api/history/{symbol}")
async def history(symbol: str, range: str = "rt"):
    symbol = data.normalize(symbol)
    _check_range(range)
    data.touch(symbol)
    try:
        res = await run_in_threadpool(data.get_history, symbol, range)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except data.YahooUnavailable as e:
        raise HTTPException(503, f"雅虎财经暂时不可用：{e}")
    except Exception as e:
        raise HTTPException(502, f"Yahoo Finance error: {e}")
    return {**res, "marketState": data.market_state()}


@app.get("/api/events/{symbol}")
async def get_events(symbol: str, range: str = "rt"):
    symbol = data.normalize(symbol)
    _check_range(range)
    data.touch(symbol)
    try:
        hist = await run_in_threadpool(data.get_history, symbol, range)
        pts = hist["points"]
    except Exception:
        pts = []
    now = int(time.time() * 1000)
    if pts:
        first_day = datetime.fromtimestamp(pts[0]["t"] / 1000, data.NY).replace(hour=0, minute=0, second=0)
        start = int(first_day.timestamp() * 1000)
        end = max(pts[-1]["t"], now) if range == "rt" else pts[-1]["t"]
    else:
        days = {"rt": 1, "5d": 7, "10d": 14, "15d": 21, "20d": 28}[range]
        start, end = now - days * 86400_000, now
    return await run_in_threadpool(events.get_events, symbol, start, end)


@app.get("/api/health")
async def health():
    return {"ok": True, "active": data.active_symbols(), "marketState": data.market_state(),
            "proxy": bool(data.PROXY), "rateLimited": data.in_cooldown()}


@app.get("/")
async def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
