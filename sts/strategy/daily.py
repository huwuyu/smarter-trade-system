from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple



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

def evaluate_trade_signal(
    price: Optional[float],
    ma5: Optional[float],
    ma20: Optional[float],
    dif: Optional[float],
    dea: Optional[float],
    macd: Optional[float],
    rsi: Optional[float],
    change_pct: Optional[float] = None,
    volume_ratio: Optional[float] = None,
    high20: Optional[float] = None,
    low20: Optional[float] = None,
) -> Dict[str, Any]:
    """本地技术面买卖点规则引擎（纯函数）。"""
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

def build_signals(metrics: Dict[str, Any]) -> List[Tuple[str, str]]:
    """返回 [(标签, 色调)]，色调取 bull/bear/warn/neutral。"""
    signals: List[Tuple[str, str]] = []
    price = metrics["price"]
    ma5 = metrics["ma5"]
    ma20 = metrics["ma20"]

    if price and ma5 and ma20:
        if price > ma5 > ma20:
            signals.append(("均线 · 多头排列", "bull"))
        elif price < ma5 < ma20:
            signals.append(("均线 · 空头排列", "bear"))
        elif ma5 > ma20:
            signals.append(("均线 · 偏多交织", "bull"))
        else:
            signals.append(("均线 · 偏空交织", "bear"))
    else:
        signals.append(("均线 · 数据不足", "neutral"))

    dif, dea, macd = metrics["dif"], metrics["dea"], metrics["macd"]
    cross = metrics["macd_cross"]
    if dif is not None and dea is not None and macd is not None:
        if cross and cross["bars_ago"] <= 3:
            label = f"MACD · 近期{'金叉' if cross['type'] == 'golden' else '死叉'}"
            signals.append((label, "bull" if cross["type"] == "golden" else "bear"))
        elif dif > dea:
            signals.append(("MACD · 多头动能", "bull"))
        else:
            signals.append(("MACD · 空头动能", "bear"))
    else:
        signals.append(("MACD · 数据不足", "neutral"))

    rsi = metrics["rsi14"]
    if rsi is not None:
        if rsi >= 70:
            signals.append((f"RSI · 超买 {rsi:.0f}", "warn"))
        elif rsi <= 30:
            signals.append((f"RSI · 超卖 {rsi:.0f}", "warn"))
        else:
            signals.append((f"RSI · 中性 {rsi:.0f}", "neutral"))

    vr = metrics["volume_ratio"] if metrics["volume_ratio"] is not None else metrics["volume_ratio_5"]
    if vr is not None:
        if vr >= 1.5:
            signals.append((f"量能 · 放量 {vr:.2f}", "warn"))
        elif vr <= 0.7:
            signals.append((f"量能 · 缩量 {vr:.2f}", "neutral"))
        else:
            signals.append((f"量能 · 平稳 {vr:.2f}", "neutral"))

    if metrics["pos20"] is not None:
        p = metrics["pos20"]
        if p >= 85:
            signals.append(("20日区间 · 接近压力", "warn"))
        elif p <= 15:
            signals.append(("20日区间 · 接近支撑", "bull"))
    return signals
