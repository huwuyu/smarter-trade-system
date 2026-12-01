from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple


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

from sts.core.common import DataUnavailable, _positive_float, _safe_float
from sts.core.indicators import _last_cross, calculate_indicators
from sts.data.market import _fetch_history, _fetch_profile, _fetch_quote, _market_cap_text, _normalize_history
from sts.strategy.daily import evaluate_trade_signal

def load_market_data(
    symbol: str, lookback: int, adjust: str, *, kind: str = "daily"
) -> Tuple[Dict[str, Any], pd.DataFrame, List[str]]:
    """拉取快照 + 资料 + 历史，并组装成一个 metrics 字典与清洗后的 DataFrame。"""
    today = date.today()
    # 多取一段时间，覆盖周末/节假日，保证 lookback 个交易日
    start = (today - timedelta(days=int(lookback * 2.2) + 45)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")

    quote_payload = _fetch_quote(symbol)
    # 东方财富被限流时不主动请求个股资料，避免继续延长封禁；
    # 名称/市值可由腾讯实时行情补齐。
    if quote_payload.get("source") == "东方财富":
        profile_payload = _fetch_profile(symbol)
    else:
        profile_payload = {"ok": False, "data": {}, "source": "", "error": ""}
    history_payload = _fetch_history(symbol, start, end, adjust, kind=kind)

    quote = quote_payload.get("data") or {}
    profile = profile_payload.get("data") or {}

    warnings: List[str] = []
    debug_errors: List[str] = []
    for payload in (quote_payload, profile_payload, history_payload):
        if payload.get("error"):
            debug_errors.append(payload["error"])

    history_source = str(history_payload.get("source") or "")
    quote_source = str(quote_payload.get("source") or "")
    if history_source == "本地缓存":
        warnings.append("所有在线数据源暂不可用，已使用本地缓存行情（可能不是最新）。")
    elif history_source == "新浪":
        warnings.append("腾讯/东方财富历史接口暂不可用，已自动切换至新浪日线数据。")

    if not history_payload.get("ok") or history_payload.get("data") is None or history_payload["data"].empty:
        raise DataUnavailable(
            "无法获取历史行情（技术分析依赖日线数据）。请检查网络或股票代码。"
            + (f" 详情：{history_payload.get('error', '')}" if history_payload.get("error") else "")
        )

    df = _normalize_history(history_payload["data"])
    df = calculate_indicators(df)

    if df.empty:
        raise DataUnavailable("历史行情清洗后为空，无法继续。")

    # 用实时快照补齐盘面，缺失时回退到最新日线
    if not quote_payload.get("ok"):
        warnings.append("实时行情接口不可用，已回退到最新日线收盘数据（可能略有延迟）。")

    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) >= 2 else last

    price = _positive_float(quote.get("最新")) or _positive_float(last["收盘"])
    prev_close = _positive_float(quote.get("昨收")) or _positive_float(prev["收盘"])
    change = _safe_float(quote.get("涨跌"))
    change_pct = _safe_float(quote.get("涨幅"))
    if change is None and price is not None and prev_close:
        change = price - prev_close
    if change_pct is None and price is not None and prev_close:
        change_pct = (price / prev_close - 1) * 100

    volume_hand = _positive_float(quote.get("总手"))
    if volume_hand is None:
        volume_hand = _positive_float(last["成交量"])
    amount = _positive_float(quote.get("金额"))
    if amount is None:
        amount = _positive_float(last["成交额"])
    turnover = _safe_float(quote.get("换手"))
    if turnover is None:
        turnover = _safe_float(last["换手率"])
    volume_ratio = _safe_float(quote.get("量比"))

    open_price = _positive_float(quote.get("今开")) or _positive_float(last["开盘"])
    high = _positive_float(quote.get("最高")) or _positive_float(last["最高"])
    low = _positive_float(quote.get("最低")) or _positive_float(last["最低"])

    profile_name = str(profile.get("股票简称") or "").strip()
    if profile_name in ("", "-", "--", "None", "nan"):
        profile_name = ""
    name = profile_name or str(quote.get("名称") or "").strip() or symbol
    industry = str(profile.get("行业") or "—").strip() or "—"

    data_date = df["日期"].iloc[-1].strftime("%Y-%m-%d")
    quote_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if (today - df["日期"].iloc[-1].date()).days > 10:
        warnings.append("最新日线数据距今较远，可能处于长期停牌或数据源未更新。")

    if len(df) < 26:
        warnings.append("有效交易日不足 26 个，MACD 等指标仅供参考。")

    # 关键价位（基于历史）
    high20 = float(df["最高"].tail(20).max())
    low20 = float(df["最低"].tail(20).min())
    high60 = float(df["最高"].tail(60).max())
    low60 = float(df["最低"].tail(60).min())
    span = (high20 - low20) or 0
    pos20 = ((price - low20) / span * 100) if span else None

    def _ret(n: int) -> Optional[float]:
        closes = df["收盘"]
        if len(closes) > n and closes.iloc[-n - 1]:
            return (closes.iloc[-1] / closes.iloc[-n - 1] - 1) * 100
        return None

    volume_ratio_5 = None
    if len(df) >= 6:
        base = float(df["成交量"].shift(1).tail(5).mean())
        if base and base > 0 and volume_hand:
            volume_ratio_5 = volume_hand / base

    ma5 = _safe_float(last["MA5"])
    ma20 = _safe_float(last["MA20"])
    dif = _safe_float(last["DIF"])
    dea = _safe_float(last["DEA"])
    macd = _safe_float(last["MACD"])
    rsi14 = _safe_float(last["RSI14"])
    atr_pct = _safe_float(last["ATR_PCT"])

    macd_cross = _last_cross(df["DIF"] - df["DEA"], df["日期"])
    ma_cross = _last_cross(df["MA5"] - df["MA20"], df["日期"])

    if price and ma20:
        price_vs_ma20 = (price / ma20 - 1) * 100
    else:
        price_vs_ma20 = None
    if price and ma5:
        price_vs_ma5 = (price / ma5 - 1) * 100
    else:
        price_vs_ma5 = None

    metrics: Dict[str, Any] = {
        "symbol": symbol,
        "name": name,
        "industry": industry,
        "data_date": data_date,
        "quote_time": quote_time,
        "price": price,
        "change": change,
        "change_pct": change_pct,
        "prev_close": prev_close,
        "open": open_price,
        "high": high,
        "low": low,
        "volume_hand": volume_hand,
        "amount": amount,
        "turnover": turnover,
        "volume_ratio": volume_ratio,
        "pe": _safe_float(quote.get("市盈率")),
        "volume_ratio_5": volume_ratio_5,
        "ma5": ma5,
        "ma20": ma20,
        "dif": dif,
        "dea": dea,
        "macd": macd,
        "rsi14": rsi14,
        "atr_pct": atr_pct,
        "high20": high20,
        "low20": low20,
        "high60": high60,
        "low60": low60,
        "pos20": pos20,
        "ret5": _ret(5),
        "ret20": _ret(20),
        "price_vs_ma20": price_vs_ma20,
        "price_vs_ma5": price_vs_ma5,
        "macd_cross": macd_cross,
        "ma_cross": ma_cross,
        "market_cap": _market_cap_text(
            _safe_float(profile.get("总市值")) or _safe_float(quote.get("总市值"))
        ),
        "float_cap": _safe_float(quote.get("流通市值")),
        "float_market_cap": _market_cap_text(
            _safe_float(profile.get("流通市值")) or _safe_float(quote.get("流通市值"))
        ),
        "data_source": "AkShare · " + " + ".join(
            ([f"{quote_source or '东方财富'}实时"] if quote_payload.get("ok") else [])
            + [f"{history_source or '东方财富'}日线" + ("" if quote_payload.get("ok") else "（收盘）")]
        ),
        "history_source": history_source or "东方财富",
        "quote_source": quote_source or "东方财富",
        "warnings": warnings,
        "debug_errors": debug_errors,
    }
    if sig2 is not None:
        try:
            guard = None
            try:
                from sts.data.portfolio_store import load_portfolio
                from sts.strategy import risk_guard as rg

                _pf, _meta = load_portfolio()
                if rg.RISK_GUARD_ENABLED and not _pf.empty:
                    guard = rg.PortfolioRiskGuard.from_portfolio(_pf, _meta)
            except Exception:  # noqa: BLE001 - 组合读不到就退回纯单股风控
                guard = None
            metrics["v2"] = sig2.evaluate(
                df, len(df) - 1, code=symbol, base_fn=evaluate_trade_signal,
                risk_guard=guard,
                industry=None if industry in ("", "—", "-") else industry,
            )
        except Exception:  # noqa: BLE001
            metrics["v2"] = None
    if stg is not None:
        try:
            metrics["mr"] = stg.build_mr_signals(df)[-1]
        except Exception:  # noqa: BLE001
            metrics["mr"] = None
    return metrics, df, warnings
