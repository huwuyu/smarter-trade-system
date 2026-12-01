"""债券周期数据：10Y 国债、曲线斜率、AAA 信用利差。

数据源：``ak.bond_china_yield()``（中债收益率曲线）。接口日期可能滞后，
因此输出必须带 ``date``，页面明确显示“数据日期”。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import pandas as pd
import streamlit as st

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False

from sts.core.common import _safe_float

GOV_CURVE = "中债国债收益率曲线"
AAA_CURVE = "中债中短期票据收益率曲线(AAA)"


def compute_bond_cycle(frame: pd.DataFrame) -> Dict[str, Any]:
    """纯函数：从原始曲线表计算债券周期字段。"""
    if frame is None or frame.empty:
        return {"error": "没有债券收益率数据"}
    df = frame.copy()
    df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
    for col in ("3月", "10年"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    gov = df[df["曲线名称"] == GOV_CURVE].dropna(subset=["日期", "10年"]).sort_values("日期")
    if gov.empty:
        return {"error": "没有国债收益率曲线"}
    last = gov.iloc[-1]
    ten = _safe_float(last.get("10年"))
    three_m = _safe_float(last.get("3月"))
    change_bp: Optional[float] = None
    if len(gov) >= 21:
        prev = _safe_float(gov.iloc[-21].get("10年"))
        if prev is not None and ten is not None:
            change_bp = (ten - prev) * 100
    slope_bp = (ten - three_m) * 100 if ten is not None and three_m is not None else None
    spread_bp: Optional[float] = None
    aaa = df[df["曲线名称"] == AAA_CURVE].dropna(subset=["日期", "10年"]).sort_values("日期")
    if not aaa.empty:
        aaa_ten = _safe_float(aaa.iloc[-1].get("10年"))
        if aaa_ten is not None and ten is not None:
            spread_bp = (aaa_ten - ten) * 100
    return {
        "date": pd.Timestamp(last["日期"]).strftime("%Y-%m-%d"),
        "ten_year": ten,
        "change_20d_bp": change_bp,
        "slope_10y_3m": slope_bp,
        "credit_spread_aaa": spread_bp,
        "source": "中债收益率曲线",
        "error": "",
    }


@st.cache_data(ttl=86400, show_spinner=False)
def load_bond_cycle() -> Dict[str, Any]:
    if not AKSHARE_AVAILABLE:
        return {"error": "akshare 不可用"}
    try:
        return compute_bond_cycle(ak.bond_china_yield())
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


__all__ = ["compute_bond_cycle", "load_bond_cycle", "GOV_CURVE", "AAA_CURVE"]
