"""交易流水的统计层：给「总览」页提供 KPI、净值曲线、回撤与分布。

只依赖 pandas，不访问网络、不读 UI，便于单测。
口径说明：
- 已实现盈亏只统计 ``卖出`` 流水；买入流水只影响持仓和现金；
- 历史卖出可能没有对应买入记录，成本价 = 卖出价 - 实现盈亏 / 数量；
- 账户初始权益用 ``当前总资产 - 累计已实现盈亏`` 反推，仅用于计算收益率/回撤，
  不是真实历史净值，页面上会标注。
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Optional

import pandas as pd

from sts.services.trades import SIDE_SELL, summarize


def _f(value: Any) -> Optional[float]:
    try:
        if value is None or str(value).strip() in ("", "-", "--", "nan"):
            return None
        f = float(value)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def sells(trades: pd.DataFrame) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame(columns=["日期", "代码", "名称", "方向", "价格", "数量", "金额", "手续费", "实现盈亏", "备注"])
    return trades[trades["方向"] == SIDE_SELL].copy()


def enrich(trades: pd.DataFrame) -> pd.DataFrame:
    """补成本价、单笔收益率、月份，便于画图。"""
    df = trades.copy()
    if df.empty:
        return df
    qty = pd.to_numeric(df["数量"], errors="coerce").replace(0, pd.NA)
    pnl = pd.to_numeric(df["实现盈亏"], errors="coerce").fillna(0.0)
    price = pd.to_numeric(df["价格"], errors="coerce")
    df["成本价"] = (price - pnl / qty).astype(float)
    cost_value = df["成本价"] * qty
    df["单笔收益率"] = (pnl / cost_value * 100).replace([math.inf, -math.inf], pd.NA)
    if "日期" in df.columns:
        df["月份"] = pd.to_datetime(df["日期"]).dt.strftime("%Y-%m")
    return df


def max_consecutive_losses(frame: pd.DataFrame) -> int:
    if frame is None or frame.empty:
        return 0
    ordered = frame.sort_values("日期", kind="stable")
    best = current = 0
    for value in ordered["实现盈亏"].fillna(0):
        if float(value) < 0:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def metrics(
    trades: pd.DataFrame,
    *,
    total_assets: Optional[float] = None,
    floating_pnl: Optional[float] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """汇总交易分析所需的所有指标。"""
    stats = summarize(trades)
    closed = sells(trades)
    pnl = pd.to_numeric(closed["实现盈亏"], errors="coerce").fillna(0.0) if not closed.empty else pd.Series(dtype=float)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    gross_profit = float(wins.sum())
    gross_loss = float(-losses.sum())
    avg_win = float(wins.mean()) if len(wins) else None
    avg_loss = float(-losses.mean()) if len(losses) else None
    payoff = (avg_win / avg_loss) if avg_win and avg_loss else None
    profit_factor = (gross_profit / gross_loss) if gross_loss else None
    realized = float(pnl.sum())
    floating = _f(floating_pnl) or 0.0
    total_pnl = realized + floating
    assets = _f(total_assets)
    initial_equity = (assets - realized) if (assets and assets > 0) else None
    return_pct = (total_pnl / initial_equity * 100) if initial_equity else None
    realized_return = (realized / initial_equity * 100) if initial_equity else None
    last_date = None
    days_since = None
    if not trades.empty:
        dates = pd.to_datetime(trades["日期"], errors="coerce").dropna()
        if not dates.empty:
            last_date = dates.max().date()
            days_since = ((today or date.today()) - last_date).days
    result = dict(stats)
    result.update({
        "realized": round(realized, 2),
        "floating": round(floating, 2),
        "total_pnl": round(total_pnl, 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "profit_factor": round(profit_factor, 2) if profit_factor is not None else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "payoff": round(payoff, 2) if payoff is not None else None,
        "initial_equity": round(initial_equity, 2) if initial_equity else None,
        "return_pct": round(return_pct, 2) if return_pct is not None else None,
        "realized_return": round(realized_return, 2) if realized_return is not None else None,
        "max_consecutive_losses": max_consecutive_losses(closed),
        "last_trade_date": last_date.isoformat() if last_date else "",
        "days_since_last": days_since,
    })
    curve = equity_curve(closed, initial_equity=initial_equity)
    result.update(max_drawdown(curve))
    result["equity_curve"] = curve
    return result


def equity_curve(closed: pd.DataFrame, initial_equity: Optional[float] = None) -> pd.DataFrame:
    """按日聚合的累计已实现盈亏 / 反推权益曲线。"""
    if closed is None or closed.empty:
        return pd.DataFrame(columns=["日期", "累计盈亏", "权益", "回撤"])
    df = closed.copy()
    df["日期"] = pd.to_datetime(df["日期"]).dt.normalize()
    daily = (
        df.groupby("日期", as_index=False)["实现盈亏"].sum()
        .sort_values("日期")
        .rename(columns={"实现盈亏": "当日盈亏"})
    )
    daily["累计盈亏"] = daily["当日盈亏"].cumsum()
    base = float(initial_equity) if initial_equity else 0.0
    daily["权益"] = base + daily["累计盈亏"]
    if base:
        # 把「期初权益」作为曲线起点，否则回撤会从第一笔交易开始算，严重偏小
        first = pd.DataFrame([{
            "日期": daily["日期"].min() - pd.Timedelta(days=1),
            "当日盈亏": 0.0,
            "累计盈亏": 0.0,
            "权益": base,
        }])
        daily = pd.concat([first, daily], ignore_index=True)
    peak = daily["权益"].cummax()
    daily["回撤"] = daily["权益"] / peak - 1 if base else 0.0
    return daily


def max_drawdown(curve: pd.DataFrame) -> Dict[str, Any]:
    if curve is None or curve.empty or "回撤" not in curve.columns:
        return {"max_drawdown": None, "max_drawdown_amount": None}
    series = pd.to_numeric(curve["回撤"], errors="coerce").dropna()
    if series.empty:
        return {"max_drawdown": None, "max_drawdown_amount": None}
    worst = float(series.min())
    amount = float(curve.loc[series.idxmin(), "权益"] - curve.loc[:series.idxmin(), "权益"].max())
    return {
        "max_drawdown": round(worst * 100, 2),
        "max_drawdown_amount": round(amount, 2),
    }


def period_filter(trades: pd.DataFrame, period: str, today: Optional[date] = None) -> pd.DataFrame:
    if trades is None or trades.empty or period in ("全部", "", None):
        return trades
    now = pd.Timestamp(today or date.today())
    df = trades.copy()
    df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
    if period == "近30天":
        return df[df["日期"] >= now - pd.Timedelta(days=30)]
    if period == "近90天":
        return df[df["日期"] >= now - pd.Timedelta(days=90)]
    if period == "今年":
        return df[df["日期"].dt.year == now.year]
    return df


def calendar_matrix(closed: pd.DataFrame, year: int, month: int) -> List[List[Dict[str, Any]]]:
    """返回按周组织的日历格子：``[{day, pnl, count}]``。"""
    import calendar as _calendar

    daily: Dict[int, Dict[str, Any]] = {}
    if closed is not None and not closed.empty:
        df = closed.copy()
        df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
        df = df.dropna(subset=["日期"])
        df = df[(df["日期"].dt.year == year) & (df["日期"].dt.month == month)]
        for day, group in df.groupby(df["日期"].dt.day):
            daily[int(day)] = {
                "pnl": float(group["实现盈亏"].fillna(0).sum()),
                "count": int(len(group)),
            }
    weeks: List[List[Dict[str, Any]]] = []
    for week in _calendar.Calendar(firstweekday=0).monthdayscalendar(year, month):
        row = []
        for day in week:
            row.append({"day": day, **daily.get(day, {"pnl": 0.0, "count": 0})})
        weeks.append(row)
    return weeks


# ---------------------------------------------------------------------------
# 单笔平仓：按 FIFO 从流水推导胜负与盈利
# ---------------------------------------------------------------------------
_CLOSED_COLUMNS = [
    "代码", "名称", "买入日", "卖出日", "数量", "买入价", "卖出价",
    "持有天数", "实现盈亏", "收益率", "结果", "匹配批次",
]


def closed_trades(trades: pd.DataFrame) -> pd.DataFrame:
    """把买卖流水配成「单笔平仓」。

    口径：每一笔卖出 = 一个单笔平仓；按时间顺序消耗该标的最早的未匹配买入；
    一笔卖出跨多个买入批次时按数量加权；手续费计入。
    卖出超过未匹配买入时标记为「未匹配」，不计入胜率。
    """
    if trades is None or trades.empty:
        return pd.DataFrame(columns=_CLOSED_COLUMNS)
    frame = trades.copy()
    frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
    frame = frame.dropna(subset=["日期"]).sort_values("日期", kind="stable")
    lots: Dict[str, List[Dict[str, Any]]] = {}
    rows: List[Dict[str, Any]] = []
    for _, trade in frame.iterrows():
        code = str(trade.get("代码") or "").strip().zfill(6)
        side = str(trade.get("方向") or "")
        qty = _f(trade.get("数量")) or 0.0
        price = _f(trade.get("价格")) or 0.0
        fee = _f(trade.get("手续费")) or 0.0
        if not code or qty <= 0 or price <= 0:
            continue
        day = pd.Timestamp(trade["日期"])
        if side == "买入":
            lots.setdefault(code, []).append({
                "qty": qty, "price": price, "fee_ps": fee / qty, "date": day,
            })
            continue
        if side != SIDE_SELL:
            continue

        open_lots = lots.setdefault(code, [])
        need = qty
        matched: List[Dict[str, Any]] = []
        while need > 1e-9 and open_lots:
            lot = open_lots[0]
            take = min(need, lot["qty"])
            matched.append({**lot, "take": take})
            lot["qty"] -= take
            need -= take
            if lot["qty"] <= 1e-9:
                open_lots.pop(0)
        matched_qty = qty - max(need, 0.0)
        if matched_qty <= 1e-9:
            rows.append({
                "代码": code, "名称": str(trade.get("名称") or ""),
                "买入日": pd.NaT, "卖出日": day, "数量": qty,
                "买入价": None, "卖出价": price, "持有天数": None,
                "实现盈亏": None, "收益率": None, "结果": "未匹配", "匹配批次": 0,
            })
            continue
        cost = sum(m["take"] * m["price"] + m["take"] * m["fee_ps"] for m in matched)
        entry_value = sum(m["take"] * m["price"] for m in matched)
        entry_price = entry_value / matched_qty
        sell_fee = fee * matched_qty / qty
        proceeds = matched_qty * price - sell_fee
        pnl = proceeds - cost
        ret = (pnl / cost * 100.0) if cost else None
        weighted_days = sum(m["take"] * (day - m["date"]).days for m in matched) / matched_qty
        result = "盈利" if pnl > 0 else "亏损" if pnl < 0 else "持平"
        if need > 1e-9:
            result = "未匹配"
        rows.append({
            "代码": code, "名称": str(trade.get("名称") or ""),
            "买入日": min(m["date"] for m in matched),
            "卖出日": day, "数量": round(matched_qty, 4),
            "买入价": round(entry_price, 4), "卖出价": round(price, 4),
            "持有天数": round(weighted_days, 1),
            "实现盈亏": round(pnl, 2),
            "收益率": round(ret, 2) if ret is not None else None,
            "结果": result, "匹配批次": len(matched),
        })
    return pd.DataFrame(rows, columns=_CLOSED_COLUMNS)


def closed_summary(closed: pd.DataFrame) -> Dict[str, Any]:
    """单笔平仓汇总：只统计盈利/亏损/持平，未匹配排除。"""
    if closed is None or closed.empty:
        return {"count": 0, "win_rate": None, "avg_win": None, "avg_loss": None,
                "payoff": None, "profit_factor": None, "avg_holding_days": None}
    valid = closed[closed["结果"].isin(["盈利", "亏损", "持平"])].copy()
    if valid.empty:
        return {"count": 0, "win_rate": None, "avg_win": None, "avg_loss": None,
                "payoff": None, "profit_factor": None, "avg_holding_days": None}
    pnl = pd.to_numeric(valid["实现盈亏"], errors="coerce").fillna(0.0)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    avg_win = float(wins.mean()) if len(wins) else None
    avg_loss = float(-losses.mean()) if len(losses) else None
    gross_profit, gross_loss = float(wins.sum()), float(-losses.sum())
    return {
        "count": int(len(valid)),
        "win_rate": round(len(wins) / len(valid) * 100, 1),
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "payoff": round(avg_win / avg_loss, 2) if avg_win and avg_loss else None,
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else None,
        "avg_holding_days": round(float(pd.to_numeric(valid["持有天数"], errors="coerce").mean()), 1)
        if pd.to_numeric(valid["持有天数"], errors="coerce").notna().any() else None,
    }
