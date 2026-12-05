"""系统级接口：健康检查、市场时钟、数据源状态、搜索。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query

from sts.api.serializers import clean
from sts.core.calendar import _market_open_now

router = APIRouter(tags=["meta"])


@router.get("/health")
def health() -> dict[str, Any]:
    """前端启动时探活：顺便返回版本与当前时间，供页头「数据 14:32」使用。"""
    from sts import __version__

    return clean({
        "ok": True,
        "version": __version__,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


@router.get("/clock")
def clock() -> dict[str, Any]:
    """交易时段状态：页头状态胶囊（交易中 / 已收盘 / 休市）与刷新节奏依赖它。"""
    try:
        is_open = bool(_market_open_now())
    except Exception:  # noqa: BLE001 - 日历异常不应拖垮界面
        is_open = False
    now = datetime.now()
    return clean({
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "time": now.strftime("%H:%M"),
        "is_open": is_open,
        "label": "交易中" if is_open else "已收盘",
    })


@router.get("/market/global-status")
def global_market_status() -> dict[str, Any]:
    """全球行情页各市场交易状态与缓存过期时间。

    按各市场本地时区（zoneinfo 自动处理夏令时）与交易日历判断：
    - 交易时段内：数据 60 秒过期，前端据此每分钟刷新；
    - 午休 / 盘前：到下一次开盘；
    - 收盘后 / 休市：到下一交易日开盘，期间不频繁拉取。
    """
    import time
    from sts.core.global_calendar import global_status

    now_ts = time.time()
    markets = global_status()
    for value in markets.values():
        value["next_refresh_in"] = max(0, int(float(value["expiry"]) - now_ts))
    active = [group for group, value in markets.items() if value["phase"] == "交易中"]
    # 全局刷新节奏：有市场在交易就 60 秒，否则按最近的一次过期时间。
    next_in = min(
        (int(value["next_refresh_in"]) for value in markets.values()),
        default=60,
    )
    return clean({
        "markets": markets,
        "active_groups": active,
        "any_open": bool(active),
        "next_refresh_in": next_in,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


@router.get("/search")
def search(q: str = Query("", description="代码 / 名称 / 拼音首字母"), limit: int = 12) -> dict[str, Any]:
    """侧栏全局搜索：复用行情页同一份股票字典，保证结果一致。"""
    term = (q or "").strip()
    if not term:
        return {"items": []}
    from sts.data.universe import _stock_search_suggestions

    try:
        raw = _stock_search_suggestions(term) or []
    except Exception as exc:  # noqa: BLE001
        return clean({"items": [], "error": f"{exc.__class__.__name__}: {exc}"})
    items = []
    for pair in raw[: max(1, limit)]:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            label, code = str(pair[0]), str(pair[1])
        else:  # 兜底：极端情况下返回的是字符串
            label, code = str(pair), str(pair)
        items.append({"label": label, "code": code})
    return {"items": items}
