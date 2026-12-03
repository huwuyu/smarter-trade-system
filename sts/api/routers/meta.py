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
