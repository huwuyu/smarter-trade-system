"""全球主要指数交易时段与缓存过期规则（不依赖 UI）。

与 :mod:`sts.core.calendar`（A 股专用）平行：这里按市场各自时区
（zoneinfo 自动处理夏令时）判断交易时段，交易日从已接入的日线数据反推，
因此能覆盖各国节假日。

对外两个函数：
- :func:`market_status`：某分组当前状态（交易中 / 午休 / 盘前 / 已收盘 / 休市）、本地时间；
- :func:`market_expiry`：该分组行情缓存的绝对过期时间（epoch 秒）。

过期规则（与 A 股 ``market_cache_expires_at`` 对齐）：
- 交易时段内：60 秒（前端据此每分钟刷新）；
- 午休：到下午开盘；
- 盘前：到当日开盘；
- 收盘后 / 非交易日：到**下一个交易日**开盘（收盘数据不频繁刷新）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

_TRADE_DAY_CACHE: Dict[str, Dict[str, object]] = {}
_TRADE_DAY_LOCK = threading.Lock()
_TRADE_DAY_TTL = 86400  # 各市场交易日集合缓存一天


@dataclass(frozen=True)
class MarketSession:
    """一个市场的交易时段定义（本地时区 + 各交易段）。"""

    group: str
    tz: str
    # 每个元素是一段连续交易：(开, 收) 本地时间 "HH:MM"。
    sessions: Tuple[Tuple[str, str], ...]


MARKET_SESSIONS: Dict[str, MarketSession] = {
    "A股": MarketSession("A股", "Asia/Shanghai", (("09:30", "11:30"), ("13:00", "15:00"))),
    "港股": MarketSession("港股", "Asia/Hong_Kong", (("09:30", "12:00"), ("13:00", "16:00"))),
    "美股": MarketSession("美股", "America/New_York", (("09:30", "16:00"),)),
    "欧洲": MarketSession("欧洲", "Europe/London", (("08:00", "16:30"),)),
    "亚太": MarketSession("亚太", "Asia/Tokyo", (("09:00", "15:00"),)),
}

#: 交易日反推源：市场 → 拉取「最近 N 个有成交的日期」的调用。
#: 放在此处做延迟导入，避免 core 层在数据层未就绪时被拖垮。
def _trading_dates(group: str, days: int = 10) -> List[date]:
    cache = _TRADE_DAY_CACHE.get(group) or {}
    now = time.time()
    if cache.get("dates") and now - float(cache.get("ts", 0)) < _TRADE_DAY_TTL:
        return list(cache["dates"])  # type: ignore[arg-type]
    rows: List[date] = []
    try:
        if group == "A股":
            from sts.core.calendar import _is_trade_day
            # A 股已有精确节假日日历，直接用它反推最近交易日。
            day = datetime.now().date()
            for offset in range(0, 15):
                candidate = day - timedelta(days=offset)
                if _is_trade_day(candidate):
                    rows.append(candidate)
                if len(rows) >= days:
                    break
        elif group == "港股":
            import akshare as ak
            df = ak.index_hk_daily_sina(symbol="HSI")
            rows = [d for d in df["date"].tolist()][-days:]
        elif group == "美股":
            from sts.data.global_market import _sina_us_daily
            import json
            import requests
            resp = requests.get(
                "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/"
                "var%20_a=/US_MinKService.getDailyK",
                params={"symbol": ".DJI"}, timeout=8,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            text = resp.text
            start, end = text.find("("), text.rfind(")")
            payload = json.loads(text[start + 1:end]) if start >= 0 and end > start else []
            rows = [datetime.strptime(r["d"], "%Y-%m-%d").date() for r in payload[-days:]]
        else:
            symbol = {"欧洲": "UKX", "亚太": "NKY"}.get(group)
            if symbol:
                import requests
                resp = requests.get(
                    "https://gi.finance.sina.com.cn/hq/daily",
                    params={"symbol": symbol, "num": days}, timeout=8,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                payload = (resp.json().get("result") or {}).get("data") or []
                rows = [datetime.strptime(r["d"], "%Y-%m-%d").date() for r in payload[-days:]]
    except Exception:  # noqa: BLE001 - 日历源失败退化为「工作日」
        pass
    if not rows:
        day = datetime.now().date()
        rows = [day - timedelta(days=i) for i in range(7) if (day - timedelta(days=i)).weekday() < 5]
    with _TRADE_DAY_LOCK:
        _TRADE_DAY_CACHE[group] = {"dates": rows, "ts": now}
    return rows


def _is_trading_day(group: str, day: date) -> bool:
    """交易日判断：历史用已成交日线（精确含节假日），未来按工作日推断。

    盘中当天的日线尚未生成，不能因为「集合里没有今天」就判成休市；
    因此最新已知交易日之后的日期按工作日推断，直到上游产出新数据。
    """
    dates = _trading_dates(group)
    if day in dates:
        return True
    if day.weekday() >= 5:
        return False
    latest = max(dates) if dates else date.min
    # 只在最新已知交易日之后做工作日推断；更早的日期以日线为准（节假日）。
    return day > latest


def _next_trading_day(group: str, after: date, limit: int = 15) -> date:
    for offset in range(1, limit + 1):
        candidate = after + timedelta(days=offset)
        if _is_trading_day(group, candidate):
            return candidate
    return after + timedelta(days=1)


def _minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


@dataclass(frozen=True)
class MarketStatus:
    group: str
    phase: str          # 交易中 / 午休 / 盘前 / 已收盘 / 休市
    local_time: str     # 市场本地时间 "HH:MM"
    trading_day: date   # 最近交易日（本地）
    expiry: float       # 行情缓存过期 epoch 秒
    source_note: str    # 说明（如夏令时/时区）


def market_status(group: str, now: Optional[datetime] = None) -> MarketStatus:
    """返回某分组当前状态与缓存过期时间。

    ``now`` 可注入做单测；默认取系统本地时间，再换算到市场时区。
    """
    session = MARKET_SESSIONS.get(group)
    if session is None:
        raise ValueError(f"未知市场分组：{group}")
    tz = ZoneInfo(session.tz)
    local = (now or datetime.now()).astimezone(tz)
    minutes = local.hour * 60 + local.minute

    # 判断本地日期是否交易日；非交易日找最近交易日与下一交易日。
    trading_day = local.date()
    if not _is_trading_day(group, trading_day):
        # 往前找最近交易日（用于展示数据时间），往后找下一交易日（用于过期）。
        recent = trading_day
        for _ in range(10):
            candidate = recent - timedelta(days=1)
            if _is_trading_day(group, candidate):
                recent = candidate
                break
            recent = candidate
        trading_day = recent

    # 分类时段
    phase = "已收盘"
    if not _is_trading_day(group, local.date()):
        phase = "休市"
    else:
        for start, end in session.sessions:
            if _minutes(start) <= minutes < _minutes(end):
                phase = "交易中"
                break
        if phase != "交易中":
            ordered = sorted(session.sessions, key=lambda s: _minutes(s[0]))
            first_start = _minutes(ordered[0][0])
            last_end = _minutes(ordered[-1][1])
            if minutes < first_start:
                phase = "盘前"
            elif any(
                _minutes(prev_end) <= minutes < _minutes(next_start)
                for (_, prev_end), (next_start, _) in zip(ordered, ordered[1:])
            ):
                phase = "午休"
            elif minutes >= last_end:
                phase = "已收盘"

    # 过期时间
    if phase == "交易中":
        expiry = (local + timedelta(seconds=60)).timestamp()
    elif phase == "盘前":
        first_start = _minutes(sorted(session.sessions, key=lambda s: _minutes(s[0]))[0][0])
        expiry = local.replace(hour=first_start // 60, minute=first_start % 60,
                               second=0, microsecond=0).timestamp()
    elif phase == "午休":
        ordered = sorted(session.sessions, key=lambda s: _minutes(s[0]))
        next_start = next(
            _minutes(start) for start, _ in ordered if _minutes(start) > minutes
        )
        expiry = local.replace(hour=next_start // 60, minute=next_start % 60,
                               second=0, microsecond=0).timestamp()
    else:  # 已收盘 / 休市 → 下一交易日开盘
        next_day = _next_trading_day(group, local.date())
        first_start = _minutes(sorted(session.sessions, key=lambda s: _minutes(s[0]))[0][0])
        expiry = datetime.combine(next_day, datetime.min.time(), tzinfo=tz).replace(
            hour=first_start // 60, minute=first_start % 60
        ).timestamp()

    return MarketStatus(
        group=group,
        phase=phase,
        local_time=local.strftime("%H:%M"),
        trading_day=trading_day,
        expiry=expiry,
        source_note=f"时区 {session.tz}（zoneinfo 自动处理夏令时）",
    )


def market_expiry(group: str, now: Optional[datetime] = None) -> float:
    """某分组行情缓存的绝对过期时间（epoch 秒）。"""
    return market_status(group, now).expiry


def global_status(now: Optional[datetime] = None) -> Dict[str, Dict[str, object]]:
    """一次性返回全部市场状态，供接口层聚合。"""
    return {
        group: {
            "phase": status.phase,
            "local_time": status.local_time,
            "trading_day": status.trading_day.isoformat(),
            "expiry": status.expiry,
            "timezone": MARKET_SESSIONS[group].tz,
            "note": status.source_note,
        }
        for group, session in MARKET_SESSIONS.items()
        for status in [market_status(group, now)]
    }
