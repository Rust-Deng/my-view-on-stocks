"""Event markers: company earnings dates and US macro releases (CPI, PPI, NFP, ADP)."""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yfinance as yf

from . import data

log = logging.getLogger(__name__)

NY = data.NY
CALENDAR_FILE = Path(__file__).with_name("macro_calendar.json")
EARNINGS_TTL = 24 * 3600
EARNINGS_PARTIAL_TTL = 3600

MACRO_TITLES = {
    "CPI": "美国 CPI",
    "PPI": "美国 PPI",
    "NFP": "非农就业（大非农）",
    "ADP": "ADP 就业（小非农）",
}


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _at(d: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=NY)


def _adp_date_for(nfp: date) -> date:
    """ADP's monthly report lands on the Wednesday before the jobs report."""
    d = nfp - timedelta(days=1)
    while d.weekday() != 2:
        d -= timedelta(days=1)
    return d


@lru_cache(maxsize=1)
def _macro_events_cached(mtime: float) -> tuple[dict, ...]:
    cal = json.loads(CALENDAR_FILE.read_text())
    events: list[dict] = []
    for kind in ("CPI", "PPI", "NFP"):
        spec = cal.get(kind, {})
        for r in spec.get("releases", []):
            d = date.fromisoformat(r["date"])
            dt = _at(d, r.get("time", spec.get("time", "08:30")))
            events.append({
                "type": kind, "title": MACRO_TITLES[kind], "t": _ms(dt),
                "date": d.isoformat(), "time": dt.strftime("%H:%M"),
                "detail": f"数据月份 {r.get('period', '')}", "estimated": False,
            })

    adp_spec = cal.get("ADP", {})
    adp_time = adp_spec.get("time", "08:15")
    overrides = {r["period"]: r for r in adp_spec.get("releases", [])}
    for r in cal.get("NFP", {}).get("releases", []):
        period = r.get("period", "")
        ov = overrides.get(period)
        d = date.fromisoformat(ov["date"]) if ov else _adp_date_for(date.fromisoformat(r["date"]))
        dt = _at(d, (ov or {}).get("time", adp_time))
        events.append({
            "type": "ADP", "title": MACRO_TITLES["ADP"], "t": _ms(dt),
            "date": d.isoformat(), "time": dt.strftime("%H:%M"),
            "detail": f"数据月份 {period}", "estimated": ov is None,
        })

    events.sort(key=lambda e: e["t"])
    return tuple(events)


def macro_events() -> list[dict]:
    return list(_macro_events_cached(CALENDAR_FILE.stat().st_mtime))


def _num(v):
    return None if v is None or pd.isna(v) else round(float(v), 4)


def _earnings_session(ts: datetime) -> str:
    t = ts.hour * 60 + ts.minute
    if t < 9 * 60 + 30:
        return "盘前"
    if t >= 16 * 60:
        return "盘后"
    return "盘中"


def _fetch_earnings(symbol: str) -> tuple[list[dict], bool]:
    """Returns (events, complete); complete is False when the history scrape failed."""
    tk = yf.Ticker(symbol)
    out: dict[str, dict] = {}

    df = None
    complete = False
    for attempt in range(data.RETRIES):
        try:
            df = tk.get_earnings_dates(limit=12)
            complete = True
            break
        except Exception as e:
            log.debug("earnings_dates failed for %s (attempt %d): %s", symbol, attempt + 1, e)
            time.sleep(min(0.3 * (attempt + 1), 2))
    if not complete:
        log.warning("earnings_dates unavailable for %s after %d attempts", symbol, data.RETRIES)

    if df is not None and not df.empty:
        for ts, row in df.iterrows():
            ts = ts.tz_convert(NY) if ts.tzinfo else ts.tz_localize(NY)
            est, rep, sur = (_num(row.get("EPS Estimate")), _num(row.get("Reported EPS")),
                             _num(row.get("Surprise(%)")))
            parts = []
            if est is not None:
                parts.append(f"EPS 预期 {est}")
            if rep is not None:
                parts.append(f"实际 {rep}")
            if sur is not None:
                parts.append(f"超预期 {sur:+.2f}%")
            d = ts.date().isoformat()
            out[d] = {
                "type": "EARNINGS", "title": f"{symbol} 财报（{_earnings_session(ts)}）",
                "t": _ms(ts.to_pydatetime()), "date": d, "time": ts.strftime("%H:%M"),
                "detail": "，".join(parts), "estimated": False,
            }

    # Fallback / supplement for the next report when the scrape above is empty.
    try:
        cal = tk.calendar or {}
        for d in cal.get("Earnings Date", []) or []:
            if isinstance(d, datetime):
                d = d.date()
            if any(abs((date.fromisoformat(k) - d).days) <= 2 for k in out):
                continue
            est = cal.get("Earnings Average")
            out[d.isoformat()] = {
                "type": "EARNINGS", "title": f"{symbol} 财报（时间待定）",
                "t": _ms(_at(d, "16:00")), "date": d.isoformat(), "time": "",
                "detail": f"EPS 预期 {round(est, 4)}" if est is not None else "",
                "estimated": True,
            }
    except Exception as e:
        log.warning("calendar failed for %s: %s", symbol, e)

    return sorted(out.values(), key=lambda e: e["t"]), complete


def _fresh(key: tuple):
    hit = data.cache.get(key, EARNINGS_TTL)
    if hit is None:
        return None
    if not hit["complete"] and data.cache.get(key, EARNINGS_PARTIAL_TTL) is None:
        return None
    return hit["events"]


def earnings_events(symbol: str, force: bool = False) -> list[dict]:
    symbol = data.normalize(symbol)
    key = (symbol, "earnings")
    if not force and (hit := _fresh(key)) is not None:
        return hit
    with data.cache.lock_for(key):
        if not force and (hit := _fresh(key)) is not None:
            return hit
        stale = (data.cache.get_stale(key) or {}).get("events", [])
        if data.in_cooldown():
            return stale
        data._throttle()
        try:
            ev, complete = _fetch_earnings(symbol)
        except Exception as e:
            log.warning("earnings fetch failed for %s: %s", symbol, e)
            return stale
        if not ev:
            return stale
        data.cache.set(key, {"events": ev, "complete": complete})
        return ev


def get_events(symbol: str, start_ms: int, end_ms: int, upcoming_n: int = 8) -> dict:
    all_events = sorted(macro_events() + earnings_events(symbol), key=lambda e: e["t"])
    now = int(time.time() * 1000)
    return {
        "symbol": data.normalize(symbol),
        "inRange": [e for e in all_events if start_ms <= e["t"] <= end_ms],
        "upcoming": [e for e in all_events if e["t"] >= now][:upcoming_n],
        "now": now,
    }
