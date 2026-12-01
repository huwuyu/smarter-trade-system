"""直接修改持仓（纠错），不生成交易流水，不改变现金。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from sts.core.common import _safe_float
from sts.core.constants import POSITION_ADJUSTMENT_CSV
from sts.data.portfolio_store import load_portfolio, portfolio_summary, save_portfolio


class PositionError(ValueError):
    pass


_COLUMNS = ["日期", "代码", "名称", "字段", "修改前", "修改后", "原因", "备注"]


def _audit(rows: list[Dict[str, Any]]) -> None:
    if not rows:
        return
    path = Path(POSITION_ADJUSTMENT_CSV)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=_COLUMNS)
    except Exception:  # noqa: BLE001
        old = pd.DataFrame(columns=_COLUMNS)
    pd.concat([old, pd.DataFrame(rows)], ignore_index=True).to_csv(
        path, index=False, encoding="utf-8"
    )


def update_position(
    code: str,
    *,
    quantity: Any,
    cost: Any,
    watch: bool,
    reason: str = "对账",
    note: str = "",
) -> Dict[str, Any]:
    df, meta = load_portfolio()
    for col in ("持仓数量", "可用数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    code = str(code or "").strip().zfill(6)
    hit = df.index[df["代码"].astype(str).str.zfill(6) == code].tolist()
    if not hit:
        raise PositionError(f"没有找到持仓 {code}；新建请用买入/录入。")
    idx = hit[0]
    old = df.loc[idx].copy()
    qty = _safe_float(quantity)
    cost_value = _safe_float(cost)
    if qty is None or qty < 0:
        raise PositionError("持仓数量不能为负。")
    if cost_value is None or cost_value < 0:
        raise PositionError("成本价不能为负。")

    price = _safe_float(old.get("现价")) or 0.0
    df.at[idx, "持仓数量"] = float(qty)
    df.at[idx, "可用数量"] = float(qty)
    df.at[idx, "成本价"] = float(cost_value)
    df.at[idx, "市值"] = round(float(qty) * price, 2)
    df.at[idx, "浮动盈亏"] = round((price - float(cost_value)) * float(qty), 2) if qty else 0.0
    df.at[idx, "盈亏比例"] = (
        round((price / float(cost_value) - 1) * 100, 2) if qty and cost_value else 0.0
    )
    df.at[idx, "自选"] = bool(watch) or bool(qty <= 0)
    rows = []
    for field in ("持仓数量", "成本价", "自选"):
        before, after = old.get(field), df.at[idx, field]
        if str(before) != str(after):
            rows.append({
                "日期": date.today().isoformat(), "代码": code,
                "名称": str(old.get("名称") or code), "字段": field,
                "修改前": before, "修改后": after, "原因": reason, "备注": note,
            })
    if qty <= 0 and not watch:
        df = df.drop(idx)
    summary = portfolio_summary(df, meta)
    meta.update({
        "market_value": summary["market_value"],
        "floating_pnl": summary["floating_pnl"],
        "total_assets": summary["total_assets"],
        "position_ratio": summary["position_ratio"],
        "as_of": date.today().isoformat(),
        "source": "修改持仓",
    })
    save_portfolio(df, meta)
    _audit(rows)
    return {"ok": True, "code": code, "quantity": float(qty), "cost": float(cost_value)}


__all__ = ["PositionError", "update_position"]
