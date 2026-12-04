"""行情页视图聚合：温度条、涨停复盘、板块双口径。

降级约定（设计方案 3.3）：
- 每个条目独立取数，互不影响；失败只影响自己的 ``status``，不抛异常；
- 条目结构：``{"value", "status": ok|unavailable|empty, "reason", "unit"}``；
- 所有数据函数可注入，便于单测 mock（默认指向真实上游）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from sts.data.concept_boards import load_concept_boards
from sts.data.flows import fetch_northbound, fetch_sector_main_flow
from sts.data.global_market import board_breadth, load_industry_boards, load_indices
from sts.data.sentiment import (
    fetch_legu_kv,
    fetch_limit_pools,
    legu_has_limits,
    parse_legu_kv,
    summarize_sentiment,
)

OK, UNAVAILABLE, EMPTY = "ok", "unavailable", "empty"

#: 沪深两市成交额口径（Q-2）：上证指数 + 深证成指，不含北交所。
TURNOVER_INDEX_NAMES = ("上证指数", "深证成指")


def _item(value: Any, status: str = OK, reason: str = "", unit: str = "") -> Dict[str, Any]:
    return {"value": value, "status": status, "reason": reason, "unit": unit}


def _unavailable(reason: str, unit: str = "") -> Dict[str, Any]:
    return _item(None, UNAVAILABLE, reason, unit)


def _err(exc: BaseException) -> str:
    return f"{exc.__class__.__name__}: {str(exc)[:80]}"


# ---------------------------------------------------------------------------
# RQ-01 市场温度条
# ---------------------------------------------------------------------------
def temperature_view(
    *,
    legu: Callable[[], Dict[str, Any]] = fetch_legu_kv,
    indices: Callable[[], List[Dict[str, Any]]] = load_indices,
    northbound: Callable[[], Optional[float]] = fetch_northbound,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    items: Dict[str, Dict[str, Any]] = {}
    sources: List[str] = []
    as_of = ""

    # 涨跌家数、涨跌停：乐咕（与 A 股广度口径一致）
    try:
        kv = legu()
        breadth = parse_legu_kv(kv)
        if breadth is None:
            raise ValueError("乐咕上涨+下跌为 0")
        as_of = breadth.get("as_of") or ""
        sources.append("乐咕")
        items["advance_decline"] = _item({"up": breadth["up"], "down": breadth["down"]}, unit="家")
        if legu_has_limits(kv):
            items["limit"] = _item(
                {"limit_up": breadth["limit_up"], "limit_down": breadth["limit_down"]}, unit="家",
            )
        else:
            items["limit"] = _unavailable("乐咕未提供涨跌停字段", "家")
    except Exception as exc:  # noqa: BLE001
        reason = _err(exc)
        items["advance_decline"] = _unavailable(reason, "家")
        items["limit"] = _unavailable(reason, "家")

    # 两市成交额：沪深两指数成交额之和（亿元）；缺任一则不给数，避免只算一半
    try:
        rows = indices()
        by_name = {str(r.get("name")): r for r in rows}
        amounts = [by_name.get(name, {}).get("amount") for name in TURNOVER_INDEX_NAMES]
        if any(a is None for a in amounts):
            raise ValueError("沪深指数成交额缺失")
        items["turnover"] = _item(round(sum(amounts) / 1e8, 2), unit="亿元")
        sources.append("腾讯")
        if not as_of and rows:
            as_of = str(rows[0].get("asof") or "")
    except Exception as exc:  # noqa: BLE001
        items["turnover"] = _unavailable(_err(exc), "亿元")

    # 北向净流入
    try:
        value = northbound()
        if value is None:
            items["northbound"] = _unavailable("北向当日数据未披露", "亿元")
        else:
            items["northbound"] = _item(value, unit="亿元")
            sources.append("东财")
    except Exception as exc:  # noqa: BLE001
        items["northbound"] = _unavailable(_err(exc), "亿元")

    # 主力资金全市场口径：Q-1 决定源未确认前不给数，不阻塞温度条上线
    items["main_net"] = _unavailable("全市场主力资金口径待确认（Q-1）", "亿元")

    stamp = as_of or (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    return {
        "as_of": stamp,
        "source": " / ".join(dict.fromkeys(sources)) or "—",
        "items": items,
    }


def temperature_all_unavailable(view: Dict[str, Any]) -> bool:
    """所有取数项都不可用时为真，用于负缓存（短 TTL，限流期间不反复打上游）。

    ``main_net`` 是确定性的「待确认」占位，不计入判断。
    """
    items = {k: v for k, v in view.get("items", {}).items() if k != "main_net"}
    return all(item.get("status") != OK for item in items.values())


# ---------------------------------------------------------------------------
# RQ-03 涨停 / 连板复盘
# ---------------------------------------------------------------------------
def sentiment_view(
    *,
    pools: Optional[Callable[[str], Dict[str, Any]]] = None,
    date_text: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """整卡降级：任一池子失败 → status=unavailable，不渲染部分数字（需求清单 RQ-03）。"""
    now = now or datetime.now()
    date_text = date_text or now.strftime("%Y%m%d")
    fetch = pools or fetch_limit_pools
    base = {"as_of": now.strftime("%Y-%m-%d %H:%M"), "source": "东财涨停池", "trade_date": date_text}
    try:
        data = fetch(date_text)
        summary = summarize_sentiment(data.get("zt"), data.get("zbgc"))
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": UNAVAILABLE, "reason": _err(exc), "metrics": None, "scope": ""}

    scope = (
        "样本：剔除 ST 与北交所；创业板 20cm 计入涨停，"
        f"其中 {summary['gem20_count']} 家为 20cm（单独标注）；"
        "炸板率 = 炸板 ÷（涨停 + 炸板）。"
    )
    status = EMPTY if summary["limit_up"] == 0 else OK
    return {**base, "status": status, "reason": "", "metrics": summary, "scope": scope}


def sentiment_unavailable(view: Dict[str, Any]) -> bool:
    return view.get("status") == UNAVAILABLE


# ---------------------------------------------------------------------------
# RQ-04 板块行业 / 概念双口径 + 主力净流入
# ---------------------------------------------------------------------------
def boards_view(
    kind: str = "industry",
    with_flow: bool = False,
    *,
    industry: Callable[[], Any] = load_industry_boards,
    concept: Callable[[], Any] = load_concept_boards,
    flows: Callable[[str], Dict[str, float]] = fetch_sector_main_flow,
) -> Dict[str, Any]:
    """返回板块榜单。概念不可用时**服务端降级为行业口径**（一次请求完成，不多打一轮）。"""
    requested = kind if kind in ("industry", "concept") else "industry"
    note = ""
    if requested == "concept":
        concept_result = concept()
        if concept_result.rows:
            effective, result = "concept", concept_result
        else:
            effective = "industry"
            result = industry()
            reason = concept_result.note or "无说明"
            note = f"降级：东财概念板块不可用，仅行业口径（{reason}）"
    else:
        effective = "industry"
        result = industry()
    if not note and getattr(result, "note", ""):
        note = result.note

    rows = [dict(r) for r in list(getattr(result, "rows", []) or [])]
    flow_available = False
    if with_flow and rows:
        try:
            flow_map = flows("概念资金流" if effective == "concept" else "行业资金流")
            for row in rows:
                row["main_net"] = flow_map.get(row["name"])
            flow_available = any(row["main_net"] is not None for row in rows)
        except Exception:  # noqa: BLE001 - 资金流失败整列隐藏，不影响榜单
            flow_available = False
    if not flow_available:
        for row in rows:
            row["main_net"] = None

    ranked = sorted(rows, key=lambda r: r.get("pct") or 0.0, reverse=True)
    return {
        "kind": effective,
        "requested_kind": requested,
        "rows": ranked,
        "all": ranked,
        "source": getattr(result, "source", ""),
        "asof": getattr(result, "asof", ""),
        "note": note,
        "breadth": board_breadth(rows),
        "flow_available": flow_available,
    }


def boards_failed(view: Dict[str, Any]) -> bool:
    return not view.get("rows")
