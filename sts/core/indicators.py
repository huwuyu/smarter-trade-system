from __future__ import annotations

from typing import Any, Dict, Optional


import numpy as np
import pandas as pd

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    from pypinyin import Style as PinyinStyle, lazy_pinyin
    PYPINYIN_AVAILABLE = True
except Exception:  # noqa: BLE001
    PinyinStyle = None  # type: ignore
    lazy_pinyin = None  # type: ignore
    PYPINYIN_AVAILABLE = False

try:
    from sts.strategy import scanner as mkt_scanner
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    from sts.strategy import strategies as stg
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    from sts.strategy import entry_rules as entry
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    from sts.strategy import ignition as coil_engine
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """计算 MA5/MA20、MACD(12,26,9)、RSI14、ATR14、量能均线。"""
    out = df.copy()
    close = out["收盘"]
    high = out["最高"]
    low = out["最低"]
    volume = out["成交量"]

    out["MA5"] = close.rolling(5, min_periods=5).mean()
    out["MA20"] = close.rolling(20, min_periods=20).mean()

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    out["DIF"] = dif
    out["DEA"] = dea
    out["MACD"] = 2 * (dif - dea)  # 国内习惯：柱体 = 2 * (DIF - DEA)

    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / 14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out["RSI14"] = 100 - 100 / (1 + rs)

    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    atr = tr.rolling(14, min_periods=1).mean()
    out["ATR_PCT"] = atr / close.replace(0, np.nan) * 100

    out["VOL_MA5"] = volume.rolling(5, min_periods=1).mean()
    return out

def _last_cross(diff: pd.Series, dates: pd.Series) -> Optional[Dict[str, Any]]:
    """找到最近一次上穿(金叉)/下穿(死叉)的位置。"""
    series = diff.dropna()
    if len(series) < 2:
        return None
    idx = series.index
    for i in range(len(series) - 1, 0, -1):
        prev = float(series.iloc[i - 1])
        curr = float(series.iloc[i])
        if prev <= 0 < curr:
            return {"type": "golden", "date": dates.iloc[i].strftime("%Y-%m-%d"),
                    "bars_ago": len(series) - 1 - i}
        if prev >= 0 > curr:
            return {"type": "dead", "date": dates.iloc[i].strftime("%Y-%m-%d"),
                    "bars_ago": len(series) - 1 - i}
    return None


def td_sequential(df: pd.DataFrame) -> pd.DataFrame:
    """神奇九转（简化版）：收盘价高于 4 根前收盘，连续 9 根标「高9」；
    低于 4 根前收盘，连续 9 根标「低9」。

    返回带 ``TD`` 列的副本（空字符串表示无信号）。
    """
    out = df.copy()
    if out.empty or "收盘" not in out.columns:
        out["TD"] = ""
        return out
    close = pd.to_numeric(out["收盘"], errors="coerce")
    up = down = 0
    direction = ""
    count = 0
    marks, counts, directions = [], [], []
    for i in range(len(close)):
        if i < 4 or pd.isna(close.iloc[i]) or pd.isna(close.iloc[i - 4]):
            up = down = 0
            direction, count = "", 0
            marks.append("")
            counts.append(0)
            directions.append("")
            continue
        if close.iloc[i] > close.iloc[i - 4]:
            up += 1
            down = 0
            direction = "up"
        elif close.iloc[i] < close.iloc[i - 4]:
            down += 1
            up = 0
            direction = "down"
        else:
            up = down = 0
            direction = ""
        count = up if direction == "up" else down if direction == "down" else 0
        if count == 9 and direction == "up":
            mark = "高9"
        elif count == 9 and direction == "down":
            mark = "低9"
        else:
            mark = ""
        if mark:
            # 计数到 9 后按截图保留 9，不立即清零；下一根重新从 1 开始
            up = down = 0
        marks.append(mark)
        counts.append(count)
        directions.append(direction)
    out["TD"] = marks
    out["TD计数"] = counts
    out["TD方向"] = directions
    return out
