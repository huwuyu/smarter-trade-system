"""账户接口：持仓（S1）、组合概览、现金校准、场外基金。

对应设计稿 S1（交易 · 持仓）与 S6（个股 · 持仓）的数据侧。
读操作全部来自 ``data/portfolio.csv`` + ``portfolio_meta.json``；
写操作只走已有的服务（``positions`` / ``cash`` / ``funds``），保证与 Streamlit 版
共用同一份账本、同一套校验。
"""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from sts.api.serializers import clean, num, records

router = APIRouter(tags=["accounts"])

FUND_TYPE = "场外基金"
ETF_TYPE = "场内基金"


def _asset_type(asset_type: str, code: str) -> str:
    """按代码段纠正 ETF 被记成「股票」的历史数据（51/52/56/58 / 15/16 为场内基金）。"""
    if asset_type in (FUND_TYPE, ETF_TYPE, "ETF/基金"):
        return FUND_TYPE if asset_type == FUND_TYPE else ETF_TYPE
    clean = str(code or "").zfill(6)
    if clean.startswith(("51", "52", "56", "58", "15", "16")):
        return ETF_TYPE
    return asset_type or "股票"


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
def _load() -> tuple[Any, dict[str, Any]]:
    from sts.data.portfolio_store import load_portfolio, normalize_portfolio

    frame, meta = load_portfolio()
    return normalize_portfolio(frame), meta


def _truthy(value: Any) -> bool:
    """把 CSV 里的 True/"True"/1/NaN 统一成 bool，避免 Series 真值歧义。"""
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "y", "是")
    return bool(value)


def _row_payload(row: Any) -> dict[str, Any]:
    """把一行持仓转成前端要的形状（含涨跌色判定所需的原始数字）。"""
    code = str(row.get("代码") or "").zfill(6)
    qty = num(row.get("持仓数量")) or 0.0
    cost = num(row.get("成本价")) or 0.0
    price = num(row.get("现价")) or 0.0
    market_value = num(row.get("市值"))
    if market_value is None:
        market_value = round(qty * price, 2)
    pnl = num(row.get("浮动盈亏"))
    if pnl is None and qty:
        pnl = round((price - cost) * qty, 2)
    pnl_pct = num(row.get("盈亏比例"))
    if pnl_pct is None and cost:
        pnl_pct = round((price / cost - 1) * 100, 2)
    asset_type = _asset_type(str(row.get("资产类型") or ""), code)
    return clean({
        "code": code,
        "name": str(row.get("名称") or code),
        "quantity": qty,
        "available": num(row.get("可用数量")),
        "cost": cost,
        "price": price,
        "market_value": market_value,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "asset_type": asset_type,
        "sector": str(row.get("板块") or "未分类"),
        "note": str(row.get("备注") or ""),
        "watched": _truthy(row.get("自选")),
    })


@router.get("/portfolio")
def portfolio(include_zero: bool = Query(True)) -> dict[str, Any]:
    """持仓列表 + 组合概览（S1 的 6 张 KPI 卡与持仓表）。"""
    from sts.data.portfolio_store import portfolio_summary

    frame, meta = _load()
    summary = portfolio_summary(frame, meta)

    rows = []
    for _, row in frame.iterrows():
        item = _row_payload(row)
        if not include_zero and (item["quantity"] or 0) <= 0:
            continue
        rows.append(item)

    # 持仓在前、按市值降序；已清仓（仅自选）排在后面
    rows.sort(key=lambda r: (r["quantity"] <= 0, -(r["market_value"] or 0)))

    # 「持仓」只算数量 > 0 的标的；清仓后仅留作自选的标的归入 watched，不占持仓名额。
    stocks = [r for r in rows if r["asset_type"] != FUND_TYPE and r["quantity"] > 0]
    funds = [r for r in rows if r["asset_type"] == FUND_TYPE and r["quantity"] > 0]
    watched = [r for r in rows if r["watched"]]

    # sector_pct 是 pandas Series，不能写 `or {}`（真值歧义），显式判断类型。
    sector_pct = summary.get("sector_pct")
    sectors: list[dict[str, Any]] = []
    if isinstance(sector_pct, pd.Series) and len(sector_pct):
        sectors = [{"name": str(name), "pct": num(value, 2)} for name, value in sector_pct.items()]
    elif isinstance(sector_pct, dict):
        sectors = [{"name": str(name), "pct": num(value, 2)} for name, value in sector_pct.items()]
    sectors.sort(key=lambda s: -(s["pct"] or 0))

    return clean({
        "rows": rows,
        "counts": {
            "all": len(stocks) + len(funds),
            "stocks": len(stocks),
            "funds": len(funds),
            "watched": len(watched),
        },
        "summary": {
            "total_assets": num(summary.get("total_assets"), 2),
            "market_value": num(summary.get("market_value"), 2),
            "cost_value": num(summary.get("cost_value"), 2),
            "floating_pnl": num(summary.get("floating_pnl"), 2),
            "floating_pnl_pct": num(summary.get("floating_pnl_pct"), 2),
            "cash": num(summary.get("cash"), 2),
            "other_assets": num(summary.get("other_assets"), 2),
            "position_ratio": num(summary.get("position_ratio"), 2),
            "top1": num(summary.get("top1"), 2),
            "top3": num(summary.get("top3"), 2),
            "hhi": num(summary.get("hhi"), 4),
            "day_pnl": num(summary.get("day_pnl"), 2),
            "day_pnl_pct": num(summary.get("day_pnl_pct"), 2),
            "as_of": summary.get("as_of"),
            "source": summary.get("source"),
        },
        "sectors": sectors,
    })


@router.get("/portfolio/summary")
def portfolio_summary_only() -> dict[str, Any]:
    """只取概览（页头副标题用，避免整表传输）。

    注意：必须注册在 ``/portfolio/{code}`` **之前**，否则会被路径参数吞掉。
    """
    from sts.data.portfolio_store import portfolio_summary

    frame, meta = _load()
    s = portfolio_summary(frame, meta)
    return clean({
        "total_assets": num(s.get("total_assets"), 2),
        "market_value": num(s.get("market_value"), 2),
        "floating_pnl": num(s.get("floating_pnl"), 2),
        "floating_pnl_pct": num(s.get("floating_pnl_pct"), 2),
        "cash": num(s.get("cash"), 2),
        "position_ratio": num(s.get("position_ratio"), 2),
        "as_of": s.get("as_of"),
        "count": int(len(frame)),
    })


@router.get("/portfolio/{code}")
def position(code: str) -> dict[str, Any]:
    """单只持仓（S6 个股 · 持仓的 KPI 与 FIFO 明细）。"""
    from sts.services.trade_analytics import closed_trades
    from sts.data.portfolio_store import load_trade_log

    frame, meta = _load()
    target = str(code).zfill(6)
    hit = frame[frame["代码"].astype(str).str.zfill(6) == target]
    if hit.empty:
        raise HTTPException(status_code=404, detail=f"没有持仓 {target}")

    item = _row_payload(hit.iloc[0])
    trades = load_trade_log()
    closed_rows: list[dict[str, Any]] = []
    closed_summary: dict[str, Any] = {}
    if trades is not None and not trades.empty:
        mine = trades[trades["代码"].astype(str).str.zfill(6) == target]
        if not mine.empty:
            closed = closed_trades(mine)
            closed_rows = records(closed)
            from sts.services.trade_analytics import closed_summary as cs

            closed_summary = clean(cs(closed))
        history = mine.copy()
        history["日期"] = history["日期"].astype(str)
    else:
        history = None

    return clean({
        "position": item,
        "fifo": closed_rows,
        "fifo_summary": closed_summary,
        "trades": records(history) if history is not None else [],
    })


@router.get("/cash")
def cash_history() -> dict[str, Any]:
    """现金余额 + 调整记录（S1 现金抽屉）。"""
    from sts.services import cash as cash_book

    frame, meta = _load()
    log = cash_book.history()
    return clean({
        "balance": num(meta.get("available_cash"), 2),
        "history": records(log),
    })


class CashPayload(BaseModel):
    amount: float = Field(..., description="校准后的可用现金")
    reason: str = "对账"
    note: str = ""


@router.post("/cash")
def set_cash(payload: CashPayload) -> dict[str, Any]:
    from sts.services import cash as cash_book

    return clean(cash_book.set_cash(payload.amount, reason=payload.reason, note=payload.note))


# ---------------------------------------------------------------------------
# 持仓纠错
# ---------------------------------------------------------------------------
class PositionPayload(BaseModel):
    quantity: float
    cost: float
    watched: bool = False
    reason: str = "对账"
    note: str = ""


@router.put("/portfolio/{code}")
def update_position(code: str, payload: PositionPayload) -> dict[str, Any]:
    """直接校正持仓（对账用，不产生流水，不动现金）。"""
    from sts.services.positions import update_position as _update

    return clean(_update(
        code,
        quantity=payload.quantity,
        cost=payload.cost,
        watch=payload.watched,
        reason=payload.reason,
        note=payload.note,
    ))
