"""出场层（StopLoss）：把"止损位怎么算"从信号逻辑里拆出来，便于单测与替换。

两种止损，刻意都只依赖历史 K 线，不用未来数据：

- **结构止损**（买入时）：``min(5 日低点 × 0.995, 现价 - 2.5×ATR)``，
  再受 ``现价 × 0.88`` 的硬底线约束（单笔亏损不超过 12%）；
- **防守止损**（持仓参考）：``max(min(10 日低点, 现价 - 2.5×ATR), 现价 × 0.88)``，
  取"更近的那一个"，避免把止损放到遥不可及的位置。

ATR 用 14 日真实波幅均值，单位是价格。
"""
from __future__ import annotations

from typing import Optional, Tuple

import pandas as pd

from sts.strategy.signals import _atr_pct_columns

ATR_MULT = 2.5
HARD_FLOOR = 0.88
BUY_LOW_WINDOW = 5
DEFENSIVE_LOW_WINDOW = 10


def atr_pct(df: pd.DataFrame, i: int) -> Optional[float]:
    return _atr_pct_columns(df["最高"], df["最低"], df["收盘"].astype(float), i)


def structural_stop(
    df: pd.DataFrame,
    i: int,
    price: float,
    *,
    low_window: int = BUY_LOW_WINDOW,
    atr_mult: float = ATR_MULT,
    floor: float = HARD_FLOOR,
) -> Optional[float]:
    """买入计划的止损价；数据不足或止损不低于现价时返回 None。"""
    try:
        atr = atr_pct(df, i)
        if not atr:
            return None
        low = float(df["最低"].iloc[max(0, i - (low_window - 1)): i + 1].min())
        stop = min(low * 0.995, price * (1 - atr_mult * atr / 100))
        stop = max(stop, price * floor)
        if stop < price:
            return round(stop, 3)
    except Exception:  # noqa: BLE001
        return None
    return None


def buy_exit(
    df: pd.DataFrame,
    i: int,
    price: float,
    *,
    atr_mult: float = ATR_MULT,
    floor: float = HARD_FLOOR,
) -> Tuple[Optional[float], Optional[float]]:
    """返回 ``(止损价, 止损幅度 0-1)``，与旧版 signal_engine 完全一致。"""
    stop = structural_stop(df, i, price, atr_mult=atr_mult, floor=floor)
    if stop is None or not price:
        return None, None
    return stop, (price - stop) / price


def defensive_stop(
    df: pd.DataFrame,
    i: int,
    price: float,
    *,
    low_window: int = DEFENSIVE_LOW_WINDOW,
    atr_mult: float = ATR_MULT,
    floor: float = HARD_FLOOR,
) -> Tuple[Optional[float], Optional[float]]:
    """持仓的防守位，返回 ``(止损价, 止损百分比)``；百分比按旧版四舍五入到 0.1。"""
    try:
        atr = atr_pct(df, i)
        low = float(df["最低"].iloc[max(0, i - (low_window - 1)): i + 1].min())
        candidates = [low]
        if atr:
            candidates.append(price * (1 - atr_mult * atr / 100))
        stop = max(min(candidates), price * floor)
        if stop < price:
            return round(stop, 3), round((price - stop) / price * 100, 1)
    except Exception:  # noqa: BLE001
        return None, None
    return None, None
