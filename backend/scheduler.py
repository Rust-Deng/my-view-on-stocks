"""Background refresh of cached data for symbols the dashboard is currently watching."""

from __future__ import annotations

import logging
import time

from apscheduler.schedulers.background import BackgroundScheduler

from . import data, events

log = logging.getLogger(__name__)

RT_INTERVAL_OPEN = 30
RT_INTERVAL_CLOSED = 10 * 60
MULTI_INTERVAL = 5 * 60
EARNINGS_INTERVAL = 24 * 3600

_last_rt_run = 0.0
_scheduler: BackgroundScheduler | None = None


def _safe(fn, *args, **kwargs):
    if data.in_cooldown():
        return
    try:
        fn(*args, **kwargs)
    except Exception as e:
        log.warning("refresh failed: %s%s: %s", fn.__name__, args, e)


def refresh_rt() -> None:
    global _last_rt_run
    interval = RT_INTERVAL_CLOSED if data.market_state() == "closed" else RT_INTERVAL_OPEN
    if time.time() - _last_rt_run < interval - 1:
        return
    _last_rt_run = time.time()
    for s in data.active_symbols():
        _safe(data.get_history, s, "rt", force=True)


def refresh_multi() -> None:
    for s in data.active_symbols():
        _safe(data.get_history, s, "5d", force=True)
        _safe(data.get_history, s, "20d", force=True)


def refresh_earnings() -> None:
    for s in data.active_symbols():
        _safe(events.earnings_events, s, force=True)


def start() -> None:
    global _scheduler
    if _scheduler:
        return
    _scheduler = BackgroundScheduler(timezone="America/New_York")
    opts = dict(max_instances=1, coalesce=True)
    _scheduler.add_job(refresh_rt, "interval", seconds=RT_INTERVAL_OPEN, id="rt", **opts)
    _scheduler.add_job(refresh_multi, "interval", seconds=MULTI_INTERVAL, id="multi", **opts)
    _scheduler.add_job(refresh_earnings, "interval", seconds=EARNINGS_INTERVAL, id="earnings", **opts)
    _scheduler.start()
    log.info("background refresh started")


def shutdown() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
