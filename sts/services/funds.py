"""场外基金持仓：纳入个人组合，按份额 + 成本净值计算市值/盈亏。

基金不是股票：估值用基金净值，不进入股票的实时行情/技术扫描；
新增/修改基金不自动扣现金（现金由「设置现金」单独维护）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from sts.core.common import _safe_float
from sts.data.funds import FUND_TYPE, fund_basic, fund_nav, normalize_fund_code
from sts.data.portfolio_store import load_portfolio, normalize_portfolio, save_portfolio


class FundError(ValueError):
    """可展示给用户的场外基金错误。"""


def positions(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty or "资产类型" not in df.columns:
        return df.iloc[0:0].copy() if df is not None else pd.DataFrame()
    return df[df["资产类型"].astype(str) == FUND_TYPE].copy()


def _recalc_meta(df: pd.DataFrame, meta: Dict[str, Any], source: str) -> Dict[str, Any]:
    updated = dict(meta)
    market_value = float(df["市值"].fillna(0).sum()) if not df.empty else 0.0
    floating = float(df["浮动盈亏"].fillna(0).sum()) if not df.empty else 0.0
    cash = _safe_float(meta.get("available_cash")) or 0.0
    other = _safe_float(meta.get("other_assets"))
    if other is None:
        old_total = _safe_float(meta.get("total_assets"))
        other = max((old_total or (market_value + cash)) - market_value - cash, 0.0)
    total_assets = market_value + cash + other
    updated.update({
        "market_value": round(market_value, 2),
        "floating_pnl": round(floating, 2),
        "available_cash": round(cash, 2),
        "other_assets": round(other, 2),
        "total_assets": round(total_assets, 2),
        "position_ratio": round(market_value / total_assets * 100, 2) if total_assets else 0.0,
        # 基金账户并入后旧的当日盈亏不再代表合并账户，等下一次行情刷新再算。
        "day_pnl": None,
        "day_pnl_pct": None,
        "source": source,
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
    })
    return updated


def upsert_fund(
    code: str,
    shares: Any,
    cost_nav: Any,
    *,
    name: str = "",
    latest_nav: Optional[float] = None,
    note: str = "",
) -> Dict[str, Any]:
    """新增/更新一只场外基金；返回最终行。"""
    clean = normalize_fund_code(code)
    if not clean:
        raise FundError("基金代码必须是 6 位数字。")
    qty = _safe_float(shares)
    cost = _safe_float(cost_nav)
    if qty is None or qty <= 0:
        raise FundError("持有份额必须大于 0。")
    if cost is None or cost <= 0:
        raise FundError("成本净值必须大于 0。")
    basic = fund_basic(clean)
    nav_info = fund_nav(clean)
    if not basic.get("name") and not nav_info.get("nav"):
        raise FundError(f"没有找到基金 {clean}：{basic.get('error') or nav_info.get('error') or '代码不存在'}")
    nav = _safe_float(latest_nav) or _safe_float(nav_info.get("nav")) or cost
    label = str(name or basic.get("name") or clean).strip() or clean

    df, meta = load_portfolio()
    row = {
        "代码": clean, "名称": label, "持仓数量": float(qty), "可用数量": float(qty),
        "成本价": float(cost), "现价": float(nav), "市值": round(float(qty) * float(nav), 2),
        "浮动盈亏": round((float(nav) - float(cost)) * float(qty), 2),
        "盈亏比例": round((float(nav) / float(cost) - 1) * 100, 2),
        "资产类型": FUND_TYPE, "板块": "—",
        "备注": note or basic.get("type", ""),
        "自选": False,
    }
    if df.empty:
        df = pd.DataFrame([row])
    else:
        match = df.index[df["代码"].astype(str).str.zfill(6) == clean].tolist()
        if match:
            idx = match[0]
            for key, value in row.items():
                if key == "名称" and str(df.at[idx, "名称"]).strip():
                    continue
                df.at[idx, key] = value
        else:
            df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
    df = normalize_portfolio(df)
    save_portfolio(df, _recalc_meta(df, meta, "场外基金"))
    return row


def refresh_navs(codes: Optional[List[str]] = None) -> Dict[str, Any]:
    """刷新基金净值；返回更新数与失败明细。"""
    df, meta = load_portfolio()
    df = normalize_portfolio(df)
    for col in ("持仓数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    funds = positions(df)
    if funds.empty:
        return {"updated": 0, "errors": []}
    wanted = {normalize_fund_code(c) for c in (codes or []) if normalize_fund_code(c)}
    errors: List[str] = []
    updated = 0
    for idx, row in funds.iterrows():
        code = normalize_fund_code(row.get("代码"))
        if not code or (wanted and code not in wanted):
            continue
        info = fund_nav(code)
        if not info.get("nav"):
            errors.append(f"{code}：{info.get('error') or '净值不可用'}")
            continue
        nav = float(info["nav"])
        qty = _safe_float(row.get("持仓数量")) or 0.0
        cost = _safe_float(row.get("成本价")) or 0.0
        df.at[idx, "现价"] = nav
        df.at[idx, "市值"] = round(qty * nav, 2)
        df.at[idx, "浮动盈亏"] = round((nav - cost) * qty, 2)
        df.at[idx, "盈亏比例"] = round((nav / cost - 1) * 100, 2) if cost else 0.0
        df.at[idx, "备注"] = str(row.get("备注") or "")
        updated += 1
    if updated:
        df = normalize_portfolio(df)
        save_portfolio(df, _recalc_meta(df, meta, "场外基金净值刷新"))
    return {"updated": updated, "errors": errors}


def set_watch(code: str, watched: bool) -> bool:
    """把场外基金加入/移出自选；不影响持仓和总资产。"""
    clean = normalize_fund_code(code)
    df, meta = load_portfolio()
    match = df.index[df["代码"].astype(str).str.zfill(6) == clean].tolist()
    if not match:
        return False
    df.at[match[0], "自选"] = bool(watched)
    df = normalize_portfolio(df)
    save_portfolio(df, _recalc_meta(df, meta, "场外基金自选"))
    return True


def remove_fund(code: str) -> bool:
    clean = normalize_fund_code(code)
    df, meta = load_portfolio()
    funds = positions(df)
    if funds.empty or clean not in funds["代码"].astype(str).str.zfill(6).values:
        return False
    df = df[df["代码"].astype(str).str.zfill(6) != clean].copy()
    df = normalize_portfolio(df)
    save_portfolio(df, _recalc_meta(df, meta, "移除场外基金"))
    return True


__all__ = ["FundError", "positions", "upsert_fund", "refresh_navs", "set_watch", "remove_fund"]
