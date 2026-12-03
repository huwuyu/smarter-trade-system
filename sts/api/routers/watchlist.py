"""自选接口（S7）：股票 + 场内 ETF + 场外基金，按类型过滤。

自选与持仓是两件事：一只股票可以同时出现在两边，但 ``watched`` 只表示「关注」。
"""
from __future__ import annotations

from typing import Any, Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from sts.api.serializers import clean, num

router = APIRouter(tags=["watchlist"])

FUND_TYPE = "场外基金"
ETF_TYPE = "场内基金"


def _lookup_name(code: str) -> str:
    """给「仅自选」的新行补一个可读名称；拿不到就返回代码。"""
    try:
        from sts.services.trades import guess_name

        name = str(guess_name(code) or "").strip()
        if name and name != code:
            return name
    except Exception:  # noqa: BLE001
        pass
    try:
        from sts.strategy.scanner import fetch_quotes

        quote = (fetch_quotes([code]) or {}).get(code) or {}
        name = str(quote.get("name") or "").strip()
        if name:
            return name
    except Exception:  # noqa: BLE001
        pass
    return code


def _classify(asset_type: str, code: str = "") -> str:
    """资产类型分类。

    账本里的「资产类型」是手工维护的，历史上 ETF 常被记成「股票」；
    这里按交易所代码段兜底纠正（51/52/56/58 = 沪市基金，15/16 = 深市基金），
    避免自选/持仓把 ETF 显示成股票。
    """
    if asset_type == FUND_TYPE:
        return "offfund"
    if asset_type in (ETF_TYPE, "ETF/基金"):
        return "etf"
    clean = str(code or "").zfill(6)
    if clean.startswith(("51", "52", "56", "58", "15", "16")):
        return "etf"
    return "stock"


@router.get("/watchlist")
def watchlist(kind: Literal["all", "stock", "offfund", "etf"] = "all") -> dict[str, Any]:
    """自选列表。场外基金不拉股票行情，只展示净值与持仓盈亏。"""
    from sts.data.portfolio_store import load_portfolio, normalize_portfolio

    frame, _meta = load_portfolio()
    frame = normalize_portfolio(frame)
    if frame.empty:
        return clean({"rows": [], "counts": {"all": 0, "stock": 0, "offfund": 0, "etf": 0}})

    watched = frame[frame["自选"].fillna(False).astype(bool)]
    rows: list[dict[str, Any]] = []
    for _, row in watched.iterrows():
        code = str(row.get("代码") or "").zfill(6)
        bucket = _classify(str(row.get("资产类型") or ""), code)
        # 展示口径也用纠正后的类型，避免「kind=etf 但类型写股票」的自相矛盾
        asset_type = {"offfund": FUND_TYPE, "etf": ETF_TYPE}.get(bucket, "股票")
        qty = num(row.get("持仓数量")) or 0.0
        cost = num(row.get("成本价")) or 0.0
        price = num(row.get("现价")) or 0.0
        rows.append(clean({
            "code": code,
            "name": str(row.get("名称") or code),
            "asset_type": asset_type,
            "kind": bucket,
            "sector": str(row.get("板块") or "未分类"),
            "price": price,
            "cost": cost,
            "quantity": qty,
            "held": qty > 0,
            "market_value": num(row.get("市值")),
            "pnl": num(row.get("浮动盈亏")),
            "pnl_pct": num(row.get("盈亏比例")),
            "note": str(row.get("备注") or ""),
        }))

    rows.sort(key=lambda r: (r["kind"], -(r["market_value"] or 0)))
    counts = {
        "all": len(rows),
        "stock": sum(1 for r in rows if r["kind"] == "stock"),
        "offfund": sum(1 for r in rows if r["kind"] == "offfund"),
        "etf": sum(1 for r in rows if r["kind"] == "etf"),
    }
    if kind != "all":
        rows = [r for r in rows if r["kind"] == kind]
    return clean({"rows": rows, "counts": counts})


class WatchPayload(BaseModel):
    watched: bool = True


@router.put("/watchlist/{code}")
def set_watch(code: str, payload: WatchPayload) -> dict[str, Any]:
    """加入 / 移出自选。场外基金走基金服务，股票走持仓表。"""
    from sts.data.portfolio_store import load_portfolio, normalize_portfolio, save_portfolio
    from sts.services import funds as fund_book

    target = str(code).zfill(6)
    if not target.isdigit() or len(target) != 6:
        raise HTTPException(status_code=422, detail="代码必须是 6 位数字")

    frame, meta = load_portfolio()
    frame = normalize_portfolio(frame)
    hit = frame.index[frame["代码"].astype(str).str.zfill(6) == target].tolist()

    # 自选与持仓是两件事（DESIGN.md：同一只股票可以同时属于两边）：
    # 账本里没有这只标的时，按「0 数量 + 自选」新建一行，而不是报 404。
    if not hit and payload.watched:
        name = _lookup_name(target)
        row = {col: "" for col in frame.columns} if len(frame.columns) else {}
        row.update({
            "代码": target,
            "名称": name,
            "持仓数量": 0.0,
            "可用数量": 0.0,
            "成本价": 0.0,
            "现价": 0.0,
            "市值": 0.0,
            "浮动盈亏": 0.0,
            "盈亏比例": 0.0,
            "资产类型": "场内基金" if target.startswith(("51", "52", "56", "58", "15", "16")) else "股票",
            "板块": "未分类",
            "备注": "仅自选，未持仓",
            "自选": True,
        })
        frame = pd.concat([frame, pd.DataFrame([row])], ignore_index=True)
        frame = normalize_portfolio(frame)
        save_portfolio(frame, meta)
        return clean({"ok": True, "code": target, "watched": True, "created": True})

    if not hit:
        raise HTTPException(status_code=404, detail=f"{target} 不在自选里")
    asset_type = str(frame.at[hit[0], "资产类型"] or "")
    if asset_type == FUND_TYPE:
        fund_book.set_watch(target, payload.watched)
        return clean({"ok": True, "code": target, "watched": payload.watched})

    frame.at[hit[0], "自选"] = bool(payload.watched)
    # 清仓且不再关注时，从持仓表移除，避免留下空行
    qty = num(frame.at[hit[0], "持仓数量"]) or 0.0
    if not payload.watched and qty <= 0:
        frame = frame.drop(hit[0])
    save_portfolio(frame, meta)
    return clean({"ok": True, "code": target, "watched": payload.watched})
