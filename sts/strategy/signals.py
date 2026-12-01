"""个股信号层（Signal）：纯技术/形态评分，不碰市场环境与止损。

输入 DataFrame + 行号，输出 v1 的 ±3 分制评分与关键指标。
不访问网络、不读文件，因此可以独立跑 pytest / 快速参数扫描。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import pandas as pd


def _ret(df: pd.DataFrame, i: int, n: int) -> Optional[float]:
    j = i - n
    if j < 0:
        return None
    a, b = float(df["收盘"].iloc[j]), float(df["收盘"].iloc[i])
    return (b / a - 1) * 100 if a else None


def _realized_vol(df: pd.DataFrame, i: int, n: int = 20) -> Optional[float]:
    """年化实现波动率（最近 n 日）。"""
    if i < n or "收盘" not in df.columns:
        return None
    seg = df["收盘"].astype(float).iloc[i - n:i + 1]
    rets = seg.pct_change().dropna()
    if len(rets) < 5:
        return None
    vol = float(rets.std() * (252 ** 0.5))
    return vol if vol > 0 else None


def _atr_pct_columns(high: pd.Series, low: pd.Series, close: pd.Series, i: int) -> Optional[float]:
    if i < 1 or len(close) < 15:
        return None
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = float(tr.iloc[max(0, i - 13): i + 1].mean())
    price = float(close.iloc[i])
    return atr / price * 100 if price else None


def base_signal(
    price: Optional[float], ma5: Optional[float], ma20: Optional[float],
    dif: Optional[float], dea: Optional[float], macd: Optional[float],
    rsi: Optional[float], change_pct: Optional[float] = None,
    volume_ratio: Optional[float] = None,
    high20: Optional[float] = None, low20: Optional[float] = None,
) -> Dict[str, Any]:
    """v1 基准评分（与 ``sts.strategy.daily.evaluate_trade_signal`` 保持一致）。"""
    score = 0
    reasons: List[str] = []

    def add(points: int, text: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"{text}（{points:+d}）")

    if price is not None and ma5 is not None and ma20 is not None:
        if price > ma5 > ma20:
            add(2, "均线多头排列")
        elif price < ma5 < ma20:
            add(-2, "均线空头排列")
        elif price > ma20:
            add(1, "站上MA20")
        elif price < ma20:
            add(-1, "跌破MA20")

    if dif is not None and dea is not None:
        if dif > dea:
            add(2 if (macd is not None and macd > 0) else 1, "MACD多头动能")
        else:
            add(-2 if (macd is not None and macd < 0) else -1, "MACD空头动能")
    elif macd is not None:
        add(1 if macd > 0 else -1, "MACD红柱" if macd > 0 else "MACD绿柱")

    if rsi is not None:
        if rsi <= 30:
            add(2, "RSI超卖")
        elif rsi >= 70:
            add(-2, "RSI超买")
        elif rsi < 45:
            add(1, "RSI低位")
        elif rsi > 55:
            add(-1, "RSI高位")

    if change_pct is not None and volume_ratio is not None:
        if volume_ratio >= 1.5 and change_pct > 0:
            add(1, "放量上涨")
        elif volume_ratio >= 1.5 and change_pct < 0:
            add(-1, "放量下跌")

    if price is not None and high20 and low20 and high20 > low20:
        pos = (price - low20) / (high20 - low20) * 100
        if pos <= 15:
            add(1, "接近20日支撑")
        elif pos >= 85:
            add(-1, "接近20日压力")

    if score >= 3:
        signal = "买点信号"
    elif score <= -3:
        signal = "卖点信号"
    elif score >= 1:
        signal = "偏多观察"
    elif score <= -1:
        signal = "偏空观察"
    else:
        signal = "观望"
    return {"signal": signal, "score": score, "reasons": reasons}


def metrics(df: pd.DataFrame, i: int) -> Dict[str, Any]:
    """抽出评分所需的单行指标（含 20 日高低点与量比）。"""
    row = df.iloc[i]
    prev = df.iloc[i - 1]
    price = float(row["收盘"])
    base_vol = float(df["成交量"].iloc[max(0, i - 5):i].mean()) if "成交量" in df.columns else None
    vol = float(row["成交量"]) if "成交量" in df.columns else None
    return {
        "price": price,
        "ma5": float(row["MA5"]) if "MA5" in df.columns and pd.notna(row["MA5"]) else None,
        "ma20": float(row["MA20"]) if "MA20" in df.columns and pd.notna(row["MA20"]) else None,
        "dif": float(row["DIF"]) if "DIF" in df.columns and pd.notna(row["DIF"]) else None,
        "dea": float(row["DEA"]) if "DEA" in df.columns and pd.notna(row["DEA"]) else None,
        "macd": float(row["MACD"]) if "MACD" in df.columns and pd.notna(row["MACD"]) else None,
        "rsi": float(row["RSI14"]) if "RSI14" in df.columns and pd.notna(row["RSI14"]) else None,
        "change_pct": (price / float(prev["收盘"]) - 1) * 100 if float(prev["收盘"]) else None,
        "volume_ratio": (vol / base_vol) if (base_vol and vol) else None,
        "high20": float(df["最高"].iloc[max(0, i - 19): i + 1].max()),
        "low20": float(df["最低"].iloc[max(0, i - 19): i + 1].min()),
    }


def score(
    df: pd.DataFrame,
    i: int,
    base_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """计算 ``{"base": ..., "score": int, "reasons": [...], "metrics": {...}}``。"""
    m = metrics(df, i)
    base = (base_fn or base_signal)(
        m["price"], m["ma5"], m["ma20"], m["dif"], m["dea"], m["macd"],
        m["rsi"], m["change_pct"], m["volume_ratio"], m["high20"], m["low20"],
    )
    return {"base": base, "score": int(base["score"]), "reasons": list(base["reasons"]), "metrics": m}


# 兼容旧名（signal_engine / 回测脚本按 _metrics 引用）
_metrics = metrics
