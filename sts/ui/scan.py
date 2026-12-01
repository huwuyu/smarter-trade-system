"""持仓技术扫描（带 60s 缓存）。

从 ``pages/portfolio.py`` 里抽出来的：它同时被持仓页和扫描页使用，
放在页面里会造成「页面 import 页面」。这里只保留缓存与数据组装，
展示逻辑仍在页面。

后续（报告 Stage 3）可把缓存装饰器换成 ``core/cache.py`` 后下沉到 services。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

import pandas as pd
import streamlit as st

from sts.core.common import _human_error
from sts.services.market import load_market_data
from sts.strategy.daily import build_signals


@st.cache_data(ttl=60, show_spinner=False)
def scan_holdings(codes: Tuple[str, ...]) -> List[Dict[str, Any]]:
    """对持仓中已填写代码的标的做一次轻量技术扫描。"""
    results: List[Dict[str, Any]] = []
    for code in codes:
        try:
            m, _, _ = load_market_data(code, 60, "qfq")
            signals = build_signals(m)
            v2 = m.get("v2") or {}
            results.append({
                "代码": code,
                "名称": m["name"],
                "最新价": m["price"],
                "今日涨跌": m["change_pct"],
                "MA5": m["ma5"],
                "MA20": m["ma20"],
                "MACD": m["macd"],
                "RSI14": m["rsi14"],
                "技术信号": " · ".join(s[0] for s in signals[:3]),
                "本地信号": v2.get("signal") or "—",
                "建议仓位": float(v2.get("position") or 0.0),
                "止损": v2.get("stop_loss"),
                "防守止损": v2.get("defensive_stop"),
                "距止损%": (
                    round((float(m["price"]) - float(v2["defensive_stop"]))
                          / float(m["price"]) * 100, 1)
                    if v2.get("defensive_stop") and m.get("price") else None
                ),
                "否决": "；".join(v2.get("vetoes") or []),
                "错误": "",
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                "代码": code, "名称": code, "最新价": None, "今日涨跌": None,
                "MA5": None, "MA20": None, "MACD": None, "RSI14": None,
                "技术信号": "—", "本地信号": "—", "建议仓位": 0.0, "止损": None,
                "防守止损": None, "距止损%": None,
                "否决": "", "错误": _human_error(exc),
            })
    return results


@st.cache_data(ttl=600, show_spinner=False)
def load_pa_bars(codes: Tuple[str, ...]) -> Dict[str, pd.DataFrame]:
    """为组合 PA 诊断预取日线；单只失败不影响其它持仓。"""
    bars_by_code: Dict[str, pd.DataFrame] = {}
    for code in codes:
        try:
            _metrics, bars, _warnings = load_market_data(code, 120, "qfq")
        except Exception:  # noqa: BLE001
            continue
        if bars is not None and len(bars):
            bars_by_code[code] = bars
    return bars_by_code
