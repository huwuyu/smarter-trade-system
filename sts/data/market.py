from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple


import numpy as np
import pandas as pd
import requests
import streamlit as st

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

from sts.core.common import DataUnavailable, _call_with_retries, _call_with_timeout, _human_error, _positive_float, _safe_float
from sts.core.constants import PROFILE_TTL_SECONDS
from sts.core.calendar import market_cache_expires_at
from sts.core import market_cache
from sts.data.feed import (
    CircuitBreaker,
    DataFeedRouter,
    FeedResult,
    QuoteSnapshot,
    _cache_path,
    _canonicalize_fallback,
    _exchange_prefix,
    _fetch_tencent_quote,
    _read_cached_history,
    _write_cached_history,
    get_router,
    reset_router,
)

def _load_cached(key: str) -> Any:
    # 读取时只认绝对 expires_at；过期就重新抓取，不做额外的清理任务。
    return market_cache.get(key)


def _fetch_quote(symbol: str) -> Dict[str, Any]:
    """实时快照：落库缓存 + 交易时段失效；腾讯优先，失败回退东方财富。"""
    key = f"quote:{symbol}"
    cached = _load_cached(key)
    if cached is not None:
        return cached
    res = get_router().quote(symbol)
    payload = {
        "ok": bool(res.ok),
        "data": res.data if res.ok else {},
        "source": res.source,
        "error": res.error,
    }
    if payload["ok"]:
        market_cache.put(key, payload, expires_at=market_cache_expires_at(kind="quote"))
    return payload

@st.cache_data(ttl=PROFILE_TTL_SECONDS, show_spinner=False)
def _fetch_profile(symbol: str) -> Dict[str, Any]:
    """个股资料：简称、行业、市值等。"""
    try:
        df = _call_with_retries(
            _call_with_timeout, ak.stock_individual_info_em, 8.0, symbol=symbol, attempts=1
        )
        mapping = dict(zip(df["item"].astype(str), df["value"]))
        return {"ok": True, "data": mapping, "source": "东方财富", "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "data": {}, "source": "", "error": _human_error(exc, "个股资料")}

def _fetch_history(
    symbol: str,
    start_date: str,
    end_date: str,
    adjust: str,
    *,
    kind: str = "daily",
) -> Dict[str, Any]:
    """历史行情：落库缓存；daily/weekly/monthly 使用不同失效时间。"""
    key = f"history:{kind}:{symbol}:{start_date}:{end_date}:{adjust}"
    cached = _load_cached(key)
    if cached is not None:
        return cached
    res = get_router().history(symbol, start_date, end_date, adjust)
    payload = {
        "ok": bool(res.ok),
        "data": res.frame,
        "source": res.source,
        "error": res.error,
        "degraded": bool(res.degraded),
    }
    if payload["ok"] and payload["data"] is not None:
        market_cache.put(key, payload, expires_at=market_cache_expires_at(kind=kind))
    return payload


def _normalize_history(raw: pd.DataFrame) -> pd.DataFrame:
    """清洗历史数据，保证后续指标计算稳定。"""
    df = raw.copy()
    if "日期" not in df.columns:
        raise DataUnavailable("历史数据缺少日期字段。")
    df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
    for col in ("开盘", "收盘", "最高", "最低", "成交量", "成交额", "振幅", "涨跌幅",
                "涨跌额", "换手率"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["日期", "收盘", "开盘", "最高", "最低"]).drop_duplicates(
        subset=["日期"]
    ).sort_values("日期")
    if df.empty:
        return df.reset_index(drop=True)

    # 备用源不提供涨跌幅/振幅，统一补齐
    for col in ("成交量", "成交额", "换手率", "涨跌额", "涨跌幅", "振幅"):
        if col not in df.columns:
            df[col] = np.nan
    prev_close = df["收盘"].shift(1)
    df["涨跌额"] = df["涨跌额"].fillna(df["收盘"].diff())
    df["涨跌幅"] = df["涨跌幅"].fillna(df["收盘"].pct_change() * 100)
    df["振幅"] = df["振幅"].fillna(
        (df["最高"] - df["最低"]) / prev_close.replace(0, np.nan) * 100
    )
    return df.reset_index(drop=True)

def _market_cap_text(value: Any) -> str:
    f = _safe_float(value)
    if f is None:
        return "—"
    if f >= 1e8:
        return f"{f / 1e8:,.2f} 亿"
    return f"{f / 1e4:,.2f} 万"

@st.cache_data(ttl=30, show_spinner=False)
def _fetch_intraday(symbol: str, days: int) -> pd.DataFrame:
    """分时行情：腾讯优先，失败时回退东方财富。"""
    df = _fetch_intraday_tx(symbol, days)
    if not df.empty:
        return df
    return _fetch_intraday_em(symbol, days)

def _fetch_intraday_tx(symbol: str, days: int) -> pd.DataFrame:
    """腾讯分时行情：days=1 当日，days=5 近 5 日。"""
    try:
        prefix = _exchange_prefix(symbol)
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
        rows: List[Tuple[Any, Any, Any]] = []
        if days <= 1:
            url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={prefix}"
            payload = requests.get(url, headers=headers, timeout=10).json()
            data = payload["data"][prefix]["data"]["data"]
            today = datetime.now().strftime("%Y-%m-%d")
            for line in data:
                parts = str(line).split()
                if len(parts) < 2:
                    continue
                hhmm, price = parts[0], parts[1]
                ts = pd.to_datetime(f"{today} {hhmm[:2]}:{hhmm[2:]}", errors="coerce")
                vol = _safe_float(parts[2]) if len(parts) > 2 else None
                rows.append((ts, _safe_float(price), vol))
        else:
            url = f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={prefix}"
            payload = requests.get(url, headers=headers, timeout=10).json()
            day_list = payload["data"][prefix]["data"]
            for day in day_list:
                date_text = str(day.get("date", ""))
                ds = (
                    f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:]}"
                    if len(date_text) == 8
                    else date_text
                )
                for line in day.get("data", []) or []:
                    parts = str(line).split()
                    if len(parts) < 2:
                        continue
                    hhmm, price = parts[0], parts[1]
                    ts = pd.to_datetime(f"{ds} {hhmm[:2]}:{hhmm[2:]}", errors="coerce")
                    vol = _safe_float(parts[2]) if len(parts) > 2 else None
                    rows.append((ts, _safe_float(price), vol))
        df = pd.DataFrame(rows, columns=["时间", "价格", "累计量"])
        df = df.dropna(subset=["时间", "价格"]).drop_duplicates("时间").sort_values("时间")
        df = df.reset_index(drop=True)
        if not df.empty:
            df["成交量"] = df["累计量"].diff().fillna(df["累计量"]).clip(lower=0)
        return df
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["时间", "价格", "成交量"])

def _fetch_intraday_em(symbol: str, days: int) -> pd.DataFrame:
    """东方财富分时回退：分钟价格 + 成交量。"""
    try:
        secid = ("1." if symbol.startswith(("5", "6", "9")) else "0.") + symbol
        params = {
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "ndays": str(max(1, days)),
            "iscr": "0",
            "iscca": "0",
        }
        resp = requests.get(
            "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
            params=params,
            timeout=10,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://quote.eastmoney.com/",
            },
        )
        data = resp.json().get("data") or {}
        rows = []
        for line in data.get("trends") or []:
            parts = str(line).split(",")
            if len(parts) < 6:
                continue
            ts = pd.to_datetime(parts[0], errors="coerce")
            price = _safe_float(parts[2])
            volume = _safe_float(parts[5]) or 0.0
            rows.append((ts, price, volume))
        df = pd.DataFrame(rows, columns=["时间", "价格", "成交量"])
        df = df.dropna(subset=["时间", "价格"]).drop_duplicates("时间").sort_values("时间")
        df = df.reset_index(drop=True)
        df["累计量"] = df["成交量"].cumsum()
        return df[["时间", "价格", "累计量", "成交量"]]
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["时间", "价格", "成交量"])

def _prev_close_before(symbol: str, first_day: date, adjust: str) -> Optional[float]:
    try:
        start = (first_day - timedelta(days=15)).strftime("%Y%m%d")
        end = (first_day - timedelta(days=1)).strftime("%Y%m%d")
        payload = _fetch_history(symbol, start, end, adjust)
        if payload.get("ok") and payload.get("data") is not None and not payload["data"].empty:
            return _positive_float(payload["data"]["收盘"].iloc[-1])
    except Exception:  # noqa: BLE001
        pass
    return None

def _fetch_intraday_cached(symbol: str, days: int) -> pd.DataFrame:
    """分时落库缓存：交易时段 60s；午休一次到 13:30；收盘后到下一交易日 09:30。"""
    key = f"intraday:{days}:{symbol}"
    cached = _load_cached(key)
    if cached is not None:
        return cached
    df = _fetch_intraday(symbol, days)
    if df is not None and not df.empty:
        market_cache.put(key, df, expires_at=market_cache_expires_at(kind="intraday"))
    return df

@st.cache_data(ttl=60, show_spinner=False)
def _fetch_intraday_fund_flow(symbol: str) -> Optional[Dict[str, Any]]:
    """东方财富分钟级资金流：主力 / 大单 / 超大单净流入。"""
    try:
        secid = ("1." if symbol.startswith(("5", "6", "9")) else "0.") + symbol
        params = {
            "lmt": "0",
            "klt": "1",
            "secid": secid,
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56",
        }
        resp = requests.get(
            "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get",
            params=params,
            timeout=8,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://quote.eastmoney.com/",
            },
        )
        data = resp.json().get("data") or {}
        klines = data.get("klines") or []
        rows: List[Dict[str, Any]] = []
        for line in klines:
            parts = str(line).split(",")
            if len(parts) < 6:
                continue
            rows.append({
                "时间": pd.to_datetime(parts[0], errors="coerce"),
                "主力": _safe_float(parts[1]),
                "小单": _safe_float(parts[2]),
                "中单": _safe_float(parts[3]),
                "大单": _safe_float(parts[4]),
                "超大单": _safe_float(parts[5]),
            })
        df = pd.DataFrame(rows).dropna(subset=["时间"])
        if df.empty:
            return None
        last = df.iloc[-1]
        large = _safe_float(last["大单"]) or 0.0
        super_large = _safe_float(last["超大单"]) or 0.0
        return {
            "series": df,
            "time": last["时间"].strftime("%H:%M"),
            "main": _safe_float(last["主力"]),
            "large": large,
            "super_large": super_large,
            "large_total": large + super_large,
            "small": _safe_float(last["小单"]),
            "medium": _safe_float(last["中单"]),
        }
    except Exception:  # noqa: BLE001
        return None

@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_margin_detail(symbol: str) -> Optional[Dict[str, Any]]:
    """融资融券明细（资金面）。优先用按日缓存的交易所快照（快、且不重复下载）。"""
    try:
        from sts.data import margin_data as _md

        row = _md.get(symbol)
        if row:
            ds = str(row.get("date") or "")
            return {
                "date": f"{ds[:4]}-{ds[4:6]}-{ds[6:]}" if len(ds) == 8 else ds,
                "buy": row.get("buy"),
                "balance": row.get("balance"),
                "short_balance": row.get("short_balance"),
                "total": None,
            }
    except Exception:  # noqa: BLE001
        pass
    try:
        is_sse = symbol.startswith(("5", "6", "9"))
        for offset in range(0, 8):
            d = date.today() - timedelta(days=offset)
            ds = d.strftime("%Y%m%d")
            try:
                if is_sse:
                    df = ak.stock_margin_detail_sse(date=ds)
                    code_col = "标的证券代码"
                else:
                    df = ak.stock_margin_detail_szse(date=ds)
                    code_col = "证券代码"
                if df is None or df.empty or code_col not in df.columns:
                    continue
                matched = df[df[code_col].astype(str).str.zfill(6) == symbol]
                if matched.empty:
                    continue
                row = matched.iloc[0]
                return {
                    "date": d.strftime("%Y-%m-%d"),
                    "buy": _safe_float(row.get("融资买入额")),
                    "balance": _safe_float(row.get("融资余额")),
                    "short_balance": _safe_float(row.get("融券余额")),
                    "total": _safe_float(row.get("融资融券余额")),
                }
            except Exception:  # noqa: BLE001
                continue
        return None
    except Exception:  # noqa: BLE001
        return None

def _resample_history(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """把日线重采样为周线/月线；日线原样返回。"""
    if df is None or df.empty or period in ("日线", "", None):
        return df
    out = df.copy()
    out["日期"] = pd.to_datetime(out["日期"])
    if period == "周线":
        rule = "W-FRI"
    elif period == "月线":
        rule = "ME"
    else:
        return df
    agg = {
        "开盘": "first", "最高": "max", "最低": "min", "收盘": "last",
        "成交量": "sum", "成交额": "sum", "换手率": "sum",
    }
    try:
        res = out.set_index("日期").resample(rule).agg(agg)
    except ValueError:
        res = out.set_index("日期").resample("M").agg(agg)
    res = res.dropna(subset=["收盘"]).reset_index()
    if res.empty:
        return df
    res["涨跌幅"] = res["收盘"].pct_change() * 100
    res["涨跌额"] = res["收盘"].diff()
    res["振幅"] = (
        (res["最高"] - res["最低"]) / res["收盘"].shift(1).replace(0, np.nan) * 100
    )
    return res
