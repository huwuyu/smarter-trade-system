"""场外基金接口：列表、净值刷新、添加/更新、底层债券穿透。

场外基金没有实时股票行情，估值依赖净值；底层债券按季度披露，
因此这里明确区分「最新净值」与「披露季度」，不把净值当实时价。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from sts.api.serializers import clean, num, records

router = APIRouter(tags=["funds"])


@router.get("/funds")
def list_funds() -> dict[str, Any]:
    """自选与持仓里的场外基金。"""
    from sts.data.portfolio_store import load_portfolio, normalize_portfolio
    from sts.services import funds as fund_book

    frame, _meta = load_portfolio()
    frame = normalize_portfolio(frame)
    held = fund_book.positions(frame)
    if held is None or len(held) == 0:
        return {"rows": [], "summary": {"count": 0, "market_value": 0.0, "pnl": 0.0}}

    rows = []
    for _, row in held.iterrows():
        qty = num(row.get("持仓数量")) or 0.0
        cost = num(row.get("成本价")) or 0.0
        nav = num(row.get("现价")) or 0.0
        rows.append(clean({
            "code": str(row.get("代码") or "").zfill(6),
            "name": str(row.get("名称") or ""),
            "shares": qty,
            "cost_nav": cost,
            "nav": nav,
            "market_value": num(row.get("市值"), 2),
            "pnl": num(row.get("浮动盈亏"), 2),
            "pnl_pct": num(row.get("盈亏比例"), 2),
            "watched": bool(row.get("自选")),
            "note": str(row.get("备注") or ""),
        }))
    rows.sort(key=lambda r: -(r["market_value"] or 0))
    return clean({
        "rows": rows,
        "summary": {
            "count": len(rows),
            "market_value": round(sum(r["market_value"] or 0 for r in rows), 2),
            "pnl": round(sum(r["pnl"] or 0 for r in rows), 2),
        },
    })


@router.post("/funds/refresh")
def refresh_navs() -> dict[str, Any]:
    """刷新全部场外基金净值。"""
    from sts.services import funds as fund_book

    return clean(fund_book.refresh_navs())


@router.get("/funds/bonds/exposure")
def bond_exposure() -> dict[str, Any]:
    """按持仓市值折算的合并债券暴露。

    只统计已披露季度的前十大持仓，按个人持仓市值加权合并同一只债券；
    未披露（如 QDII 股票型）的基金单独列出，不参与合并。
    """
    from sts.data import funds as fund_data
    from sts.data.portfolio_store import load_portfolio, normalize_portfolio
    from sts.services import funds as fund_book

    frame, _meta = load_portfolio()
    frame = normalize_portfolio(frame)
    held = fund_book.positions(frame)
    if held is None or len(held) == 0:
        return {"ok": True, "data": {"bonds": [], "funds": [], "total": 0.0}}

    merged: dict[str, dict[str, Any]] = {}
    per_fund: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    total = 0.0
    for _, row in held.iterrows():
        code = str(row.get("代码") or "").zfill(6)
        market_value = float(row.get("市值") or 0)
        try:
            bond = fund_data.fund_bond_holdings(code)
        except Exception as exc:  # noqa: BLE001
            skipped.append({"code": code, "reason": str(exc)[:80]})
            continue
        rows = bond.get("rows")
        if rows is None or len(rows) == 0:
            skipped.append({"code": code, "reason": "无债券持仓披露"})
            continue
        top = rows.head(10)
        for _, b in top.iterrows():
            name = str(b.get("债券名称") or "").strip()
            weight = num(b.get("占净值比例")) or 0.0
            if not name or weight <= 0:
                continue
            amount = round(market_value * weight / 100, 2)
            total += amount
            item = merged.setdefault(name, {"name": name, "amount": 0.0, "weight_sum": 0.0, "funds": []})
            item["amount"] = round(item["amount"] + amount, 2)
            item["weight_sum"] = round(item["weight_sum"] + weight, 2)
            item["funds"].append(code)
        per_fund.append({
            "code": code,
            "market_value": round(market_value, 2),
            "quarter": bond.get("quarter") or "",
            "summary": fund_data.fund_bond_summary(rows),
        })

    bonds = sorted(merged.values(), key=lambda b: -b["amount"])
    return clean({
        "ok": True,
        "data": {
            "bonds": bonds,
            "funds": per_fund,
            "skipped": skipped,
            "total": round(total, 2),
        },
    })


@router.get("/funds/{code}")
def fund_detail(code: str) -> dict[str, Any]:
    """基金信息 + 净值历史 + 股票/债券穿透（S7 基金下钻）。

    穿透按基金类型分流：债券基金看底层债券，指数/股票/QDII/混合看前十大股票。
    """
    from sts.data import funds as fund_data
    from sts.services.fund_analysis import analyze_fund

    info = fund_data.fund_basic(code) or {}
    nav = fund_data.fund_nav(code) or {}
    try:
        history = fund_data.fund_nav_history(code)
    except Exception as exc:  # noqa: BLE001
        history = None
        history_error = str(exc)
    else:
        history_error = ""
    try:
        analysis = analyze_fund(code)
    except Exception as exc:  # noqa: BLE001
        analysis = {"code": code, "error": str(exc)}
        analysis_error = str(exc)
    else:
        analysis_error = ""

    return clean({
        "code": code,
        "info": info,
        "nav": nav,
        "history": records(history) if history is not None else [],
        "history_error": history_error,
        "analysis": analysis,
        "analysis_error": analysis_error,
    })


class FundPayload(BaseModel):
    shares: float = Field(..., gt=0)
    cost_nav: float = Field(..., gt=0)
    name: str = ""
    latest_nav: float | None = None
    note: str = ""


@router.post("/funds/{code}")
def upsert_fund(code: str, payload: FundPayload) -> dict[str, Any]:
    """新增 / 更新一只场外基金（按份额 + 成本净值记账）。"""
    from sts.services import funds as fund_book

    return clean(fund_book.upsert_fund(
        code, payload.shares, payload.cost_nav,
        name=payload.name, latest_nav=payload.latest_nav, note=payload.note,
    ))


@router.delete("/funds/{code}")
def remove_fund(code: str) -> dict[str, Any]:
    from sts.services import funds as fund_book

    if not fund_book.remove_fund(code):
        raise HTTPException(status_code=404, detail=f"没有找到基金 {code}")
    return clean({"ok": True, "code": code})


