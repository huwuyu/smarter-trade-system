"""现金账户：单独设置现金余额，并记录每次调整。

现金不再是「记账的副产品」：它允许用户按券商/银行实际余额校准。
修改持仓、批量同步不影响现金；加仓/减仓按交易金额和费用影响现金。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from sts.core.common import _safe_float
from sts.core.constants import CASH_LOG_CSV
from sts.data.portfolio_store import load_portfolio, portfolio_summary, save_portfolio

_COLUMNS = ["日期", "调整前", "调整后", "差额", "原因", "备注"]


class CashError(ValueError):
    """可展示给用户的现金设置错误。"""


def _path(path: Optional[Path]) -> Path:
    return Path(path) if path else CASH_LOG_CSV


def history(path: Optional[Path] = None) -> pd.DataFrame:
    target = _path(path)
    if not target.exists():
        return pd.DataFrame(columns=_COLUMNS)
    try:
        frame = pd.read_csv(target)
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=_COLUMNS)
    for col in _COLUMNS:
        if col not in frame.columns:
            frame[col] = ""
    numeric = ["调整前", "调整后", "差额"]
    for col in numeric:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
    for col in ("原因", "备注"):
        frame[col] = frame[col].fillna("").astype(str).str.strip()
    return frame[_COLUMNS].dropna(subset=["日期"]).reset_index(drop=True)


def set_cash(
    target: Any,
    *,
    reason: str = "对账",
    note: str = "",
    day: Any = None,
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    """把可用现金校准到 ``target``，生成一条现金调整记录。"""
    value = _safe_float(target)
    if value is None:
        raise CashError("现金必须是数字。")
    df, meta = load_portfolio()
    before = _safe_float(meta.get("available_cash")) or 0.0
    summary = portfolio_summary(df, meta)
    market_value = float(summary.get("market_value") or 0.0)
    old_total = float(summary.get("total_assets") or (market_value + before))
    other_assets = max(old_total - market_value - before, 0.0)
    delta = value - before

    meta = dict(meta)
    meta["available_cash"] = round(value, 2)
    meta["other_assets"] = round(other_assets, 2)
    meta["total_assets"] = round(market_value + value + other_assets, 2)
    meta["as_of"] = str(date.today())
    meta["source"] = "现金对账"
    save_portfolio(df, meta)

    row = {
        "日期": str(day or date.today()),
        "调整前": round(before, 2),
        "调整后": round(value, 2),
        "差额": round(delta, 2),
        "原因": str(reason or "对账").strip() or "对账",
        "备注": str(note or "").strip(),
    }
    target_path = _path(path)
    existing = history(target_path)
    frame = pd.concat([existing, pd.DataFrame([row])], ignore_index=True)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(target_path, index=False, encoding="utf-8")
    return {"ok": True, "before": round(before, 2), "after": round(value, 2), "delta": round(delta, 2)}


__all__ = ["CashError", "history", "set_cash"]
