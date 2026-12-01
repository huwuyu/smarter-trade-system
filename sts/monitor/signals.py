
from __future__ import annotations









import threading

import time



from datetime import date, timedelta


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

from sts.core.common import DataUnavailable, _call_with_timeout, _safe_float

from sts.core.indicators import calculate_indicators

from sts.data.market import _canonicalize_fallback, _exchange_prefix, _fetch_intraday, _fetch_intraday_fund_flow, _normalize_history, _prev_close_before

from sts.strategy.daily import evaluate_trade_signal

def _get_signal_snapshot(code: str) -> Dict[str, Any]:
    """取日线指标用于本地买卖点判断，缓存 5 分钟。"""
    now = time.time()
    with _SIGNAL_CACHE_LOCK:
        cached = _SIGNAL_CACHE.get(code)
        if cached and now - cached["ts"] < 300:
            return cached["data"]
    prefix = _exchange_prefix(code)
    end = date.today().strftime("%Y%m%d")
    start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
    raw = _call_with_timeout(
        ak.stock_zh_a_hist_tx,
        20.0,
        symbol=prefix,
        start_date=start,
        end_date=end,
        adjust="qfq",
    )
    df = calculate_indicators(_normalize_history(_canonicalize_fallback(raw, "腾讯")))
    if df.empty:
        raise DataUnavailable("买卖点判断缺少日线数据")
    last = df.iloc[-1]
    close = float(last["收盘"])
    returns = df["收盘"].astype(float).pct_change() * 100
    volatility_20d = float(returns.tail(20).std())
    big_move_ratio = float((returns.tail(60).abs() >= 5).mean())
    prev_close = df["收盘"].shift(1)
    true_range = pd.concat(
        [
            df["最高"] - df["最低"],
            (df["最高"] - prev_close).abs(),
            (df["最低"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_pct = float(true_range.rolling(14).mean().iloc[-1] / close * 100)
    cycle_high = float(df["最高"].tail(60).max())
    cycle_low = float(df["最低"].tail(60).min())
    cycle_position = (
        (close - cycle_low) / (cycle_high - cycle_low) * 100
        if cycle_high > cycle_low
        else 50.0
    )
    if volatility_20d >= 3.5 or big_move_ratio >= 0.20:
        regime = "高波动"
    elif volatility_20d <= 1.5:
        regime = "低波动"
    else:
        regime = "中波动"
    data = {
        "ma5": _safe_float(last.get("MA5")),
        "ma20": _safe_float(last.get("MA20")),
        "dif": _safe_float(last.get("DIF")),
        "dea": _safe_float(last.get("DEA")),
        "macd": _safe_float(last.get("MACD")),
        "rsi": _safe_float(last.get("RSI14")),
        "high20": float(df["最高"].tail(20).max()),
        "low20": float(df["最低"].tail(20).min()),
        "volatility_20d": volatility_20d,
        "big_move_ratio": big_move_ratio,
        "atr_pct": atr_pct,
        "cycle_high": cycle_high,
        "cycle_low": cycle_low,
        "cycle_position": cycle_position,
        "regime": regime,
        "guard_vetoes": [],
    }
    if sig2 is not None:
        try:
            data["guard_vetoes"] = sig2.limit_guard(df, len(df) - 1) + sig2.event_guard(
                code, df["日期"].iloc[-1]
            )
        except Exception:  # noqa: BLE001
            data["guard_vetoes"] = []
    with _SIGNAL_CACHE_LOCK:
        _SIGNAL_CACHE[code] = {"ts": now, "data": data}
    return data

_SIGNAL_CACHE: Dict[str, Dict[str, Any]] = {}

_SIGNAL_CACHE_LOCK = threading.Lock()

def _minute_macd(prices: pd.Series) -> Optional[Dict[str, float]]:
    if len(prices.dropna()) < 30:
        return None
    series = prices.astype(float)
    ema12 = series.ewm(span=12, adjust=False).mean()
    ema26 = series.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd = (dif - dea) * 2
    return {
        "dif": float(dif.iloc[-1]),
        "dea": float(dea.iloc[-1]),
        "macd": float(macd.iloc[-1]),
        "prev_dif": float(dif.iloc[-2]),
        "prev_dea": float(dea.iloc[-2]),
    }

def _minute_rsi(prices: pd.Series, window: int = 14) -> Optional[float]:
    series = prices.astype(float).dropna()
    if len(series) < window + 1:
        return None
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(window).mean()
    loss = (-delta.clip(upper=0)).rolling(window).mean()
    last_gain = float(gain.iloc[-1])
    last_loss = float(loss.iloc[-1])
    if last_loss == 0 and last_gain == 0:
        return 50.0
    if last_loss == 0:
        return 100.0
    if last_gain == 0:
        return 0.0
    rs = last_gain / last_loss
    return 100 - 100 / (1 + rs)

def _intraday_signal_snapshot(
    code: str, quote: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _INTRA_SIGNAL_LOCK:
        cached = _INTRA_SIGNAL_CACHE.get(code)
        if cached and now - float(cached["ts"]) < 60:
            return cached["data"]
    intra = _fetch_intraday(code, 1)
    if intra is None or intra.empty:
        return None
    prices = intra["价格"].astype(float)
    volumes = intra["成交量"].fillna(0).astype(float)
    cum_vol = volumes.cumsum()
    vwap_series = (prices * volumes).cumsum() / cum_vol.replace(0, np.nan)
    avg_volume = float(volumes[volumes > 0].mean()) if (volumes > 0).any() else 0.0
    flow = _fetch_intraday_fund_flow(code)

    intra5 = _fetch_intraday(code, 5)
    five_vwap = None
    five_position = None
    five_change = None
    five_high = None
    five_low = None
    if intra5 is not None and not intra5.empty:
        five_prices = intra5["价格"].astype(float)
        five_volumes = intra5["成交量"].fillna(0).astype(float)
        five_cum = five_volumes.cumsum()
        five_vwap_series = (five_prices * five_volumes).cumsum() / five_cum.replace(0, np.nan)
        five_vwap = _safe_float(five_vwap_series.iloc[-1])
        five_high = float(five_prices.max())
        five_low = float(five_prices.min())
        if five_high > five_low:
            five_position = (float(prices.iloc[-1]) - five_low) / (five_high - five_low) * 100
        first_day = intra5["时间"].iloc[0].normalize().date()
        five_base = _prev_close_before(code, first_day, "qfq") or float(five_prices.iloc[0])
        if five_base:
            five_change = (float(prices.iloc[-1]) / five_base - 1) * 100
    data = {
        "price": float(prices.iloc[-1]),
        "vwap": _safe_float(vwap_series.iloc[-1]),
        "macd": _minute_macd(prices),
        "rsi": _minute_rsi(prices),
        "vol_ratio": _safe_float((quote or {}).get("量比")),
        "last_minute_volume": float(volumes.iloc[-1]),
        "avg_minute_volume": avg_volume,
        "volume_compare": (
            float(volumes.iloc[-1]) / avg_volume if avg_volume > 0 else None
        ),
        "flow_main": _safe_float((flow or {}).get("main")),
        "flow_large_total": _safe_float((flow or {}).get("large_total")),
        "flow_small": _safe_float((flow or {}).get("small")),
        "five_vwap": five_vwap,
        "five_position": five_position,
        "five_change": five_change,
        "five_high": five_high,
        "five_low": five_low,
    }
    with _INTRA_SIGNAL_LOCK:
        _INTRA_SIGNAL_CACHE[code] = {"ts": now, "data": data}
    return data

_INTRA_SIGNAL_LOCK = threading.Lock()

_INTRA_SIGNAL_CACHE: Dict[str, Dict[str, Any]] = {}

def evaluate_combined_signal(
    price: float,
    daily: Dict[str, Any],
    intraday: Optional[Dict[str, Any]],
    change_pct: Optional[float] = None,
) -> Dict[str, Any]:
    """日线技术面 + 分时指标综合评分。"""
    base = evaluate_trade_signal(
        price,
        daily.get("ma5"),
        daily.get("ma20"),
        daily.get("dif"),
        daily.get("dea"),
        daily.get("macd"),
        daily.get("rsi"),
        change_pct,
        (intraday or {}).get("vol_ratio"),
        daily.get("high20"),
        daily.get("low20"),
    )
    score = int(base["score"])
    reasons = [f"日线：{text}" for text in base["reasons"]]

    def add(points: int, text: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"分时：{text}（{points:+d}）")

    five_position = _safe_float((intraday or {}).get("five_position"))
    if intraday:
        macd = intraday.get("macd") or {}
        dif = _safe_float(macd.get("dif"))
        dea = _safe_float(macd.get("dea"))
        prev_dif = _safe_float(macd.get("prev_dif"))
        prev_dea = _safe_float(macd.get("prev_dea"))
        if dif is not None and dea is not None:
            if dif > dea:
                add(1, "MACDFS 多头")
                if prev_dif is not None and prev_dea is not None and prev_dif <= prev_dea:
                    add(1, "MACDFS 金叉")
            else:
                add(-1, "MACDFS 空头")
                if prev_dif is not None and prev_dea is not None and prev_dif >= prev_dea:
                    add(-1, "MACDFS 死叉")

        vwap = _safe_float(intraday.get("vwap"))
        if vwap:
            if price > vwap:
                add(1, "价格站上分时均价")
            elif price < vwap:
                add(-1, "价格跌破分时均价")

        volume_compare = _safe_float(intraday.get("volume_compare"))
        if volume_compare is not None and volume_compare >= 1.8:
            add(1 if price >= (vwap or price) else -1, "成交对比放量")

        large_total = _safe_float(intraday.get("flow_large_total"))
        if large_total is not None:
            if large_total > 0:
                add(1, "大单净流入")
            elif large_total < 0:
                add(-1, "大单净流出")

        rsi = _safe_float(intraday.get("rsi"))
        if rsi is not None:
            if rsi <= 30:
                add(1, "分时 RSI 超卖")
            elif rsi >= 70:
                add(-1, "分时 RSI 超买")

        five_vwap = _safe_float(intraday.get("five_vwap"))
        if five_vwap:
            if price > five_vwap:
                add(1, "站上5日分时均价")
            elif price < five_vwap:
                add(-1, "跌破5日分时均价")

        if five_position is not None:
            if five_position >= 85:
                add(-2, "5日高位，禁止追买")
            elif five_position <= 15:
                add(2, "5日低位")

        five_change = _safe_float(intraday.get("five_change"))
        if five_change is not None:
            if five_change >= 8:
                add(-1, "5日涨幅较大")
            elif five_change <= -8:
                add(1, "5日跌幅较大")

        if five_position is not None:
            if five_position >= 85 and score > 0:
                score = 0
                reasons.append("5日位置过高，取消买点")
            elif five_position <= 15 and score < 0:
                score = 0
                reasons.append("5日位置过低，取消卖点")

    ma5 = _safe_float(daily.get("ma5"))
    ma20 = _safe_float(daily.get("ma20"))
    dif_d = _safe_float(daily.get("dif"))
    dea_d = _safe_float(daily.get("dea"))
    macd_d = _safe_float(daily.get("macd"))
    cycle_position = _safe_float(daily.get("cycle_position"))
    regime = str(daily.get("regime") or "中波动")

    daily_bear = bool(
        ma20
        and price < ma20
        and (
            ma5 is None
            or ma5 < ma20
            or (
                dif_d is not None
                and dea_d is not None
                and macd_d is not None
                and dif_d < dea_d
                and macd_d < 0
            )
        )
    )
    daily_bull = bool(
        ma20
        and ma5
        and price > ma20
        and ma5 > ma20
        and dif_d is not None
        and dea_d is not None
        and dif_d > dea_d
    )
    if daily_bear and score > 0:
        score = 0
        reasons.append("日线空头，禁止买入")
    if daily_bull and score < 0:
        score = 0
        reasons.append("日线多头，禁止卖出")

    if cycle_position is not None and cycle_position >= 85 and score > 0:
        score = 0
        reasons.append(f"60日高位 {cycle_position:.0f}%，禁止追买")

    guard_vetoes = daily.get("guard_vetoes") or []
    if guard_vetoes and score > 0:
        score = 0
        reasons.append("熔断/公告否决：" + "；".join(guard_vetoes))

    if regime == "高波动":
        if score > 0 and (five_position is None or five_position > 60):
            score = 0
            reasons.append("高波动，5日位置不够低，取消买点")
        if cycle_position is not None and cycle_position >= 75 and score > 0:
            score = 0
            reasons.append("高波动+60日高位，取消买点")
        if 0 < score < 5:
            score = 0
            reasons.append("高波动，买点需评分≥5")

    if score >= 4:
        signal = "买点信号"
    elif score <= -4:
        signal = "卖点信号"
    elif score >= 2:
        signal = "偏多观察"
    elif score <= -2:
        signal = "偏空观察"
    else:
        signal = "观望"
    return {
        "signal": signal,
        "score": score,
        "reasons": reasons,
        "regime": regime,
        "cycle_position": cycle_position,
    }
