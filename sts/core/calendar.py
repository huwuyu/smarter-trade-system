"""交易日历 / 交易时段判断（不依赖 UI 和数据层）。"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional

import pandas as pd

try:
    import akshare as ak
except Exception:  # noqa: BLE001
    ak = None  # type: ignore

from sts.core.common import _call_with_timeout


_TRADE_CAL_CACHE: Dict[str, Any] = {"ts": 0.0, "dates": set()}
_TRADE_CAL_LOCK = threading.Lock()


def _is_trade_day(day: date) -> bool:
    now = time.time()
    with _TRADE_CAL_LOCK:
        if now - float(_TRADE_CAL_CACHE["ts"]) < 86400:
            dates = _TRADE_CAL_CACHE["dates"]
            return day in dates if dates else day.weekday() < 5
    try:
        df = _call_with_timeout(ak.tool_trade_date_hist_sina, 15.0)
        dates = set(pd.to_datetime(df["trade_date"]).dt.date)
        with _TRADE_CAL_LOCK:
            _TRADE_CAL_CACHE["ts"] = now
            _TRADE_CAL_CACHE["dates"] = dates
        return day in dates if dates else day.weekday() < 5
    except Exception:  # noqa: BLE001
        with _TRADE_CAL_LOCK:
            _TRADE_CAL_CACHE["ts"] = now
            _TRADE_CAL_CACHE["dates"] = set()
        return day.weekday() < 5

def _monitor_phase(now: datetime) -> str:
    if not _is_trade_day(now.date()):
        return "非交易日"
    minutes = now.hour * 60 + now.minute
    if minutes < 9 * 60 + 30:
        return "盘前"
    if 9 * 60 + 30 <= minutes < 11 * 60 + 30:
        return "交易中"
    if 11 * 60 + 30 <= minutes < 13 * 60:
        return "午休"
    if 13 * 60 <= minutes < 15 * 60:
        return "交易中"
    return "已收盘"

def _market_open_now() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= minutes < 11 * 60 + 30) or (
        13 * 60 <= minutes < 15 * 60
    )

def _next_trade_day_start(now: datetime) -> datetime:
    """下一个交易日 09:30；非交易日/收盘后/周末/节假日都顺延。"""
    for offset in range(1, 31):
        day = (now + timedelta(days=offset)).date()
        if _is_trade_day(day):
            return datetime.combine(day, datetime.min.time()).replace(hour=9, minute=30)
    return now + timedelta(days=1)


def market_cache_expires_at(now: Optional[datetime] = None, *, kind: str = "quote") -> float:
    """行情缓存失效时间（epoch 秒）。

    规则：
    - 交易日 09:30 前：到 09:30；
    - 09:30–11:30：quote/intraday/daily/5day 60s；weekly 30min；monthly 2h；
    - 11:30–13:30：只抓一次，统一到 13:30；
    - 13:30–15:00：同上午的短 TTL；
    - 15:00 后 / 非交易日：下一个交易日 09:30。
    """
    now = now or datetime.now()
    kind = (kind or "quote").lower()
    if not _is_trade_day(now.date()):
        return _next_trade_day_start(now).timestamp()
    minutes = now.hour * 60 + now.minute
    if minutes < 9 * 60 + 30:
        return now.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    if minutes >= 15 * 60:
        return _next_trade_day_start(now).timestamp()
    if 11 * 60 + 30 <= minutes < 13 * 60 + 30:
        return now.replace(hour=13, minute=30, second=0, microsecond=0).timestamp()

    if kind == "weekly":
        ttl = 30 * 60
    elif kind == "monthly":
        ttl = 2 * 60 * 60
    else:
        ttl = 60
    expiry = now + timedelta(seconds=ttl)
    session_end = now.replace(hour=11, minute=30, second=0, microsecond=0)
    if minutes >= 13 * 60 + 30:
        session_end = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if expiry > session_end:
        expiry = session_end
    return expiry.timestamp()


def _next_session_start(now: datetime) -> datetime:
    today = now.date()
    minutes = now.hour * 60 + now.minute
    if _is_trade_day(today):
        if minutes < 9 * 60 + 30:
            return now.replace(hour=9, minute=30, second=0, microsecond=0)
        if 11 * 60 + 30 <= minutes < 13 * 60:
            return now.replace(hour=13, minute=0, second=0, microsecond=0)
    for offset in range(1, 31):
        day = today + timedelta(days=offset)
        if _is_trade_day(day):
            return datetime.combine(day, datetime.min.time()).replace(hour=9)
    return now + timedelta(hours=1)
