"""指数日K 与分时（腾讯）。S-1 已实测：``sh000001`` / ``sz399001`` 两条接口均可直接返回数据。

- 日K：``web.ifzq.gtimg.cn/appstock/app/fqkline/get``，行格式 ``[日期, 开, 收, 高, 低, 量]``；
- 分时：``web.ifzq.gtimg.cn/appstock/app/minute/query``，行格式 ``"hhmm 价 累计量 累计额"``。

纯解析函数（``parse_*``）与联网函数（``fetch_*``）分离，便于离线单测。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

import requests

from sts.core.common import _safe_float

_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
_TIMEOUT = 10
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"


def parse_kline_rows(payload: Mapping[str, Any], code: str) -> List[Dict[str, Any]]:
    """腾讯日K 响应 → 日线字典列表（按日期升序）。"""
    node = ((payload.get("data") or {}).get(code) or {})
    rows = node.get("qfqday") or node.get("day") or []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if len(row) < 6:
            continue
        open_, close, high, low, volume = (_safe_float(row[i]) for i in (1, 2, 3, 4, 5))
        if None in (open_, close, high, low, volume):
            continue
        out.append({
            "日期": str(row[0]),
            "开盘": open_, "收盘": close, "最高": high, "最低": low,
            "成交量": volume,
        })
    return out


def parse_minute_rows(payload: Mapping[str, Any], code: str, day: str) -> List[Dict[str, Any]]:
    """腾讯分时响应 → IntradayRow 结构（时间/价格/累计量/成交量）。

    ``day`` 形如 ``2026-12-03``，用于拼接完整时间戳（与个股分时接口格式一致）。
    成交量 = 相邻累计量之差；首分钟取累计量本身。
    """
    node = ((payload.get("data") or {}).get(code) or {})
    lines = ((node.get("data") or {}).get("data")) or []
    out: List[Dict[str, Any]] = []
    prev_cum: Optional[float] = None
    for line in lines:
        parts = str(line).split()
        if len(parts) < 3:
            continue
        hhmm, price, cum = parts[0], _safe_float(parts[1]), _safe_float(parts[2])
        if price is None or cum is None or len(hhmm) != 4:
            continue
        volume = cum if prev_cum is None else max(cum - prev_cum, 0.0)
        prev_cum = cum
        out.append({
            "时间": f"{day} {hhmm[:2]}:{hhmm[2:]}:00",
            "价格": price,
            "累计量": cum,
            "成交量": volume,
        })
    return out


def fetch_daily(code: str, days: int) -> List[Dict[str, Any]]:
    """最近 ``days`` 个交易日日K（升序）。失败抛异常。"""
    resp = requests.get(
        KLINE_URL, params={"param": f"{code},day,,,{days},qfq"},
        headers=_HEADERS, timeout=_TIMEOUT,
    )
    return parse_kline_rows(resp.json(), code)


def fetch_minute(code: str) -> List[Dict[str, Any]]:
    """当日分时。失败抛异常；非交易日返回空列表。"""
    resp = requests.get(MINUTE_URL, params={"code": code}, headers=_HEADERS, timeout=_TIMEOUT)
    day = datetime.now().strftime("%Y-%m-%d")
    return parse_minute_rows(resp.json(), code, day)


def previous_close(bars: List[Dict[str, Any]], today: str) -> Optional[float]:
    """昨收：若最后一根是当日则取倒数第二根，否则取最后一根。"""
    if not bars:
        return None
    if bars[-1]["日期"] == today and len(bars) >= 2:
        return bars[-2]["收盘"]
    return bars[-1]["收盘"]
