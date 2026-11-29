"""均值回归策略（反转市用）：超卖买入、短持有、快离场。

与趋势策略互补：
- 趋势策略：拿 10–40 天，靠大盈利单
- 均值回归：拿 1–3 天，靠高胜率小盈利
"""
from __future__ import annotations

from typing import Dict, List, Optional

import pandas as pd


def _bollinger(close: pd.Series, n: int = 20, k: float = 2.0):
    mid = close.rolling(n).mean()
    std = close.rolling(n).std()
    return mid, mid - k * std, mid + k * std


def build_mr_signals(
    df: pd.DataFrame,
    rsi_buy: float = 30.0,
    rsi_sell: float = 55.0,
    position: float = 0.10,
    stop_pct: float = 0.03,
    hold_days: int = 3,
) -> List[Dict[str, object]]:
    """返回与 bp.build_signals 对齐的信号列表（下标 21 起）。"""
    close = df["收盘"].astype(float)
    rsi = df.get("RSI14")
    _, lower, _ = _bollinger(close)
    out: List[Dict[str, object]] = []
    for i in range(21, len(df)):
        r = float(rsi.iloc[i]) if rsi is not None and pd.notna(rsi.iloc[i]) else None
        px = float(close.iloc[i])
        lo = float(lower.iloc[i]) if pd.notna(lower.iloc[i]) else None
        signal = "观望"
        if r is not None and r <= rsi_buy and lo is not None and px <= lo:
            signal = "买点信号"
        elif r is not None and r >= rsi_sell:
            signal = "卖点信号"
        out.append({
            "signal": signal,
            "position": position if signal == "买点信号" else 0.0,
            "stop": round(px * (1 - stop_pct), 3) if signal == "买点信号" else None,
            "regime": None,
            "time_stop": hold_days,
        })
    return out
