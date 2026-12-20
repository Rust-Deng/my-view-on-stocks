"""Price data from Yahoo Finance (via yfinance) with an in-memory cache."""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

log = logging.getLogger(__name__)


def _detect_proxy() -> str | None:
    """MVS_PROXY wins; otherwise standard env vars / macOS system proxy settings."""
    explicit = os.environ.get("MVS_PROXY")
    if explicit is not None:
        return explicit or None
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("http")


PROXY = _detect_proxy()
if PROXY:
    yf.config.network.proxy = PROXY
    log.info("Using proxy for Yahoo Finance")

RETRIES = 8
RATE_LIMIT_COOLDOWN = 90
_cooldown_until = 0.0

NY = ZoneInfo("America/New_York")

RANGES = ("rt", "5d", "10d", "15d", "20d")
MULTI_DAY_N = {"10d": 10, "15d": 15, "20d": 20}

# Seconds a cached value is considered fresh when served by the API.
# The scheduler refreshes ahead of these, so API requests rarely hit Yahoo.
TTL = {"rt": 30, "rt_closed": 600, "5d": 300, "multi": 300}

# Symbols requested by the frontend within this window are kept warm by the scheduler.
ACTIVE_WINDOW = 30 * 60

# Minimum gap between two outgoing Yahoo requests, to avoid rate limiting.
MIN_REQUEST_GAP = 0.4


class _Cache:
    def __init__(self) -> None:
        self._data: dict[tuple, tuple[float, object]] = {}
        self._locks: dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()

    def lock_for(self, key: tuple) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, key: tuple, ttl: float):
        item = self._data.get(key)
        if item and time.time() - item[0] < ttl:
            return item[1]
        return None

    def get_stale(self, key: tuple):
        item = self._data.get(key)
        return item[1] if item else None

    def set(self, key: tuple, value) -> None:
        self._data[key] = (time.time(), value)


cache = _Cache()

_active: dict[str, float] = {}
_active_lock = threading.Lock()

_throttle_lock = threading.Lock()
_last_request = 0.0


def touch(symbol: str) -> None:
    with _active_lock:
        _active[symbol] = time.time()


def active_symbols() -> list[str]:
    now = time.time()
    with _active_lock:
        for s in [s for s, t in _active.items() if now - t > ACTIVE_WINDOW]:
            del _active[s]
        return list(_active)


def _throttle() -> None:
    global _last_request
    with _throttle_lock:
        wait = MIN_REQUEST_GAP - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()


class YahooUnavailable(RuntimeError):
    pass


def in_cooldown() -> bool:
    return time.time() < _cooldown_until


def _with_retries(fetch):
    """Retry transient network errors; back off globally when Yahoo rate-limits us."""
    global _cooldown_until
    if in_cooldown():
        raise YahooUnavailable(f"Yahoo rate limited, retrying in {int(_cooldown_until - time.time())}s")
    last: Exception | None = None
    for attempt in range(RETRIES):
        _throttle()
        try:
            return fetch()
        except LookupError:
            raise
        except Exception as e:
            last = e
            if "Rate limit" in str(e) or "Too Many Requests" in str(e):
                _cooldown_until = time.time() + RATE_LIMIT_COOLDOWN
                break
            time.sleep(min(0.3 * (attempt + 1), 2))
    raise YahooUnavailable(f"{type(last).__name__}: {last}")


def normalize(symbol: str) -> str:
    return symbol.strip().upper()


def market_state(now: datetime | None = None) -> str:
    """Rough US equity session by New York clock (exchange holidays not considered)."""
    now = (now or datetime.now(NY)).astimezone(NY)
    if now.weekday() >= 5:
        return "closed"
    t = now.time()
    if dtime(4, 0) <= t < dtime(9, 30):
        return "pre"
    if dtime(9, 30) <= t < dtime(16, 0):
        return "regular"
    if dtime(16, 0) <= t < dtime(20, 0):
        return "post"
    return "closed"


def _session_of(ts: pd.Timestamp) -> str:
    t = ts.time()
    if t < dtime(9, 30):
        return "pre"
    if t >= dtime(16, 0):
        return "post"
    return "regular"


def _frame_to_points(df: pd.DataFrame, with_session: bool) -> list[dict]:
    if df is None or df.empty:
        return []
    df = df.dropna(subset=["Close"])
    idx = df.index.tz_convert(NY) if df.index.tz is not None else df.index.tz_localize(NY)
    points = []
    for ts, row in zip(idx, df.itertuples(index=False)):
        p = {
            "t": int(ts.timestamp() * 1000),
            "o": round(float(row.Open), 4),
            "h": round(float(row.High), 4),
            "l": round(float(row.Low), 4),
            "c": round(float(row.Close), 4),
            "v": int(row.Volume) if not pd.isna(row.Volume) else 0,
        }
        if with_session:
            p["s"] = _session_of(ts)
        points.append(p)
    return points


def _history(symbol: str, **kwargs) -> tuple[pd.DataFrame, dict]:
    def fetch():
        tk = yf.Ticker(symbol)
        try:
            df = tk.history(auto_adjust=False, raise_errors=True, **kwargs)
        except Exception as e:
            msg = str(e).lower()
            if "delisted" in msg or "no data found" in msg or "not found" in msg:
                raise LookupError(f"No data for {symbol}") from e
            raise
        return df, (tk.history_metadata or {})
    return _with_retries(fetch)


def _to_ms(v) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v * 1000)
    return int(pd.Timestamp(v).timestamp() * 1000)


def _fetch_rt(symbol: str) -> dict:
    df, meta = _history(symbol, period="1d", interval="1m", prepost=True)
    if df.empty and not meta:
        raise LookupError(f"No data for {symbol}")
    points = _frame_to_points(df, with_session=True)

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    regular_price = meta.get("regularMarketPrice")
    last = points[-1]["c"] if points else regular_price
    ref = regular_price if regular_price is not None else last

    quote = {
        "symbol": symbol,
        "name": meta.get("longName") or meta.get("shortName") or symbol,
        "currency": meta.get("currency", "USD"),
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
        "price": ref,
        "last": last,
        "prevClose": prev_close,
        "change": (ref - prev_close) if (ref is not None and prev_close) else None,
        "changePct": ((ref - prev_close) / prev_close * 100) if (ref is not None and prev_close) else None,
        "extLast": last if points and points[-1]["s"] != "regular" else None,
        "dayHigh": meta.get("regularMarketDayHigh"),
        "dayLow": meta.get("regularMarketDayLow"),
        "volume": meta.get("regularMarketVolume"),
        "marketTime": _to_ms(meta.get("regularMarketTime")),
    }
    return {"symbol": symbol, "range": "rt", "points": points, "prevClose": prev_close,
            "quote": quote, "updated": int(time.time() * 1000)}


def _fetch_5d(symbol: str) -> dict:
    df, _ = _history(symbol, period="5d", interval="5m")
    if df.empty:
        raise LookupError(f"No data for {symbol}")
    return {"symbol": symbol, "range": "5d", "points": _frame_to_points(df, False),
            "updated": int(time.time() * 1000)}


def _fetch_multi(symbol: str) -> pd.DataFrame:
    """~20+ trading days of 15m bars; sliced into 10d/15d/20d on read."""
    start = (datetime.now(NY) - timedelta(days=40)).date()
    df, _ = _history(symbol, start=start, interval="15m")
    if df.empty:
        raise LookupError(f"No data for {symbol}")
    return df


def _last_n_trading_days(df: pd.DataFrame, n: int) -> pd.DataFrame:
    idx = df.index.tz_convert(NY)
    days = sorted(set(idx.date))[-n:]
    return df[pd.Index(idx.date).isin(days)]


def _cached(key: tuple, ttl: float, fetch, force: bool = False):
    if not force:
        hit = cache.get(key, ttl)
        if hit is not None:
            return hit
    with cache.lock_for(key):
        if not force:
            hit = cache.get(key, ttl)
            if hit is not None:
                return hit
        try:
            value = fetch()
        except Exception:
            stale = cache.get_stale(key)
            if stale is not None:
                log.warning("Fetch failed for %s, serving stale data", key)
                return stale
            raise
        cache.set(key, value)
        return value


def get_history(symbol: str, rng: str, force: bool = False) -> dict:
    symbol = normalize(symbol)
    if rng not in RANGES:
        raise ValueError(f"range must be one of {RANGES}")
    if rng == "rt":
        ttl = TTL["rt"] if market_state() != "closed" else TTL["rt_closed"]
        return _cached((symbol, "rt"), ttl, lambda: _fetch_rt(symbol), force)
    if rng == "5d":
        return _cached((symbol, "5d"), TTL["5d"], lambda: _fetch_5d(symbol), force)

    df = _cached((symbol, "multi"), TTL["multi"], lambda: _fetch_multi(symbol), force)
    sliced = _last_n_trading_days(df, MULTI_DAY_N[rng])
    return {"symbol": symbol, "range": rng, "points": _frame_to_points(sliced, False),
            "updated": int(cache._data[(symbol, "multi")][0] * 1000)}


def get_quote(symbol: str) -> dict:
    return get_history(symbol, "rt")["quote"]
