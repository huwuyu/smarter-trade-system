#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
STS — Smarter Trade System
==========================

本地看盘与 AI 技术面分析系统（单文件版）

技术栈
------
* UI      : Streamlit（纯 Python，自带网页交互界面）
* 数据源  : AkShare（A 股实时快照 + 日线历史行情，数据来自东方财富）
* 图表    : Plotly（交互式 K 线、均线、成交量、MACD）
* 分析    : OpenAI 兼容大模型 API（默认 DeepSeek）+ 本地规则引擎降级

安装依赖（推荐 Python 3.10+）
------------------------------
    python3 -m venv .venv
    source .venv/bin/activate            # Windows: .venv\\Scripts\\activate
    pip install -r requirements.txt

运行
----
    ./run.sh
    # 或：
    streamlit run app.py

（Streamlit 应用必须通过 ``streamlit run`` 启动，不能直接 ``python app.py``）

配置大模型（可选，不配置也能用本地规则引擎）
--------------------------------------------
    export AI_API_KEY="sk-xxxx"
    export AI_BASE_URL="https://api.deepseek.com/v1"   # 可选，默认值
    export AI_MODEL="deepseek-chat"                    # 可选，默认值

也可以直接在侧边栏「AI 设置」里临时填写（仅保存在当前会话，不会落盘）。

模块划分（方便后续移植到 Rust / GPUI）
--------------------------------------
1. 数据层   : 获取实时快照 + 历史 K 线（含重试、超时、缓存）
2. 指标层   : 纯函数计算 MA / MACD / RSI / ATR 等，无 UI 依赖
3. 分析层   : 组装上下文 -> 大模型 / 本地规则 -> Markdown 报告
4. UI 层    : Streamlit 渲染，只消费上面三层的结果

免责声明：本工具仅用于学习与辅助分析，输出不构成任何投资建议。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import io
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import streamlit.components.v1 as components
from streamlit_autorefresh import st_autorefresh
from plotly.subplots import make_subplots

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
    import scanner as mkt_scanner  # 全市场选股（沪深，不含科创）
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    import strategies as stg  # 均值回归策略（反转市）
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    import signal_engine as sig2  # 市场状态 / 熔断 / 事件 门控
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    import entry_rules as entry  # 起爆/低吸规则（五日位置 + 两级预警 + 风控）
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    import ignition as coil_engine  # 盘前蓄势池（建池 / 读写）
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

# ---------------------------------------------------------------------------
# 依赖导入容错：akshare 缺失时给出友好提示，而不是直接 traceback
# ---------------------------------------------------------------------------
try:
    import akshare as ak  # noqa: F401
    AKSHARE_AVAILABLE = True
    AKSHARE_IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover - 依赖环境不同
    ak = None
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
APP_TITLE = "STS · Smarter Trade System"
DEFAULT_SYMBOL = "600519"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"

# 中国 A 股习惯：红涨绿跌
UP_COLOR = "#e5484d"
DOWN_COLOR = "#16a34a"
MA5_COLOR = "#3b82f6"
MA20_COLOR = "#f59e0b"

LOOKBACK_MIN, LOOKBACK_MAX, LOOKBACK_DEFAULT, LOOKBACK_STEP = 60, 1200, 250, 20
ADJUST_MAP = {"前复权": "qfq", "后复权": "hfq", "不复权": ""}
QUOTE_TTL_SECONDS = 30
PROFILE_TTL_SECONDS = 300
HISTORY_TTL_SECONDS = 86400
CACHE_DIR = Path(__file__).resolve().parent / ".cache"
PORTFOLIO_DIR = Path(__file__).resolve().parent / "data"
PORTFOLIO_CSV = PORTFOLIO_DIR / "portfolio.csv"
PORTFOLIO_META = PORTFOLIO_DIR / "portfolio_meta.json"
TRADE_LOG_CSV = PORTFOLIO_DIR / "trade_log.csv"


class DataUnavailable(Exception):
    """数据不可用（网络/接口/代码错误）的统一异常。"""


def _safe_float(value: Any) -> Optional[float]:
    """把 akshare/接口返回的各种奇怪值安全地转成 float。"""
    if value is None:
        return None
    if isinstance(value, (int, float, np.integer, np.floating)):
        f = float(value)
        return None if np.isnan(f) else f
    text = str(value).strip().replace(",", "")
    if text in ("", "-", "--", "None", "nan", "NaN"):
        return None
    try:
        f = float(text)
        return None if np.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _positive_float(value: Any) -> Optional[float]:
    """价格/成交量等应大于 0；返回 None 表示无效。"""
    f = _safe_float(value)
    if f is None or f <= 0:
        return None
    return f


def _human_error(exc: Exception, context: str = "") -> str:
    """把底层异常翻译成给用户看的一句话。"""
    raw = str(exc) or exc.__class__.__name__
    if any(k in raw for k in ("timed out", "TimeoutError", "ReadTimeout", "ConnectTimeout",
                              "秒未响应")):
        msg = "请求超时"
    elif any(k in raw for k in ("限流", "请求过多", "RateLimit", "Push2RateLimit")):
        msg = "数据源请求过于频繁，已被临时限流，请稍后再试"
    elif any(k in raw for k in ("Connection", "Max retries", "NameResolution",
                                "getaddrinfo", "NewConnectionError", "urlopen")):
        msg = "网络连接失败"
    elif any(k in raw for k in ("JSON", "Expecting value", "decode")):
        msg = "数据源返回格式异常"
    else:
        msg = raw[:120] or "未知错误"
    return f"{context}：{msg}" if context else msg


def _call_with_retries(fn, *args, attempts: int = 2, delay: float = 0.6, **kwargs):
    """轻度重试（网络抖动时很常见）。"""
    last_exc: Optional[Exception] = None
    for i in range(max(1, attempts)):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if i < attempts - 1:
                time.sleep(delay * (i + 1))
    raise last_exc  # type: ignore[misc]


def _call_with_timeout(fn, timeout: float = 12.0, *args, **kwargs):
    """给没有 timeout 参数的 akshare 接口加一层线程超时保护。"""
    box: Dict[str, Any] = {"result": None, "error": None}

    def _target() -> None:
        try:
            box["result"] = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"请求超过 {timeout:.0f} 秒未响应")
    if box["error"] is not None:
        raise box["error"]
    return box["result"]


# ---------------------------------------------------------------------------
# 数据层
# ---------------------------------------------------------------------------
def _fetch_tencent_quote(symbol: str) -> Dict[str, Any]:
    """腾讯实时行情备用源（东方财富 push2 被限流时使用）。"""
    url = f"https://qt.gtimg.cn/q={_exchange_prefix(symbol)}"
    resp = requests.get(
        url,
        timeout=8,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
    )
    resp.raise_for_status()
    resp.encoding = "gbk"
    text = resp.text.strip()
    if "=" not in text:
        raise ValueError("腾讯行情返回格式异常")
    payload = text.split("=", 1)[1].strip().strip(";").strip('"')
    fields = payload.split("~")
    if len(fields) < 50 or not fields[1].strip():
        raise ValueError("腾讯行情未返回有效数据")

    def num(index: int) -> Optional[float]:
        return _safe_float(fields[index])

    amount_wan = num(37)
    total_cap_yi = num(45)
    float_cap_yi = num(44)
    return {
        "名称": fields[1].strip(),
        "最新": num(3),
        "昨收": num(4),
        "今开": num(5),
        "总手": num(6),
        "涨跌": num(31),
        "涨幅": num(32),
        "最高": num(33),
        "最低": num(34),
        "金额": amount_wan * 10000 if amount_wan is not None else None,
        "换手": num(38),
        "市盈率": num(39),
        "量比": num(49),
        "总市值": total_cap_yi * 1e8 if total_cap_yi is not None else None,
        "流通市值": float_cap_yi * 1e8 if float_cap_yi is not None else None,
    }


@st.cache_data(ttl=QUOTE_TTL_SECONDS, show_spinner=False)
def _fetch_quote(symbol: str) -> Dict[str, Any]:
    """实时快照：腾讯优先，失败时回退东方财富。"""
    errors: List[str] = []
    try:
        mapping = _fetch_tencent_quote(symbol)
        return {"ok": True, "data": mapping, "source": "腾讯", "error": ""}
    except Exception as exc:  # noqa: BLE001
        errors.append(_human_error(exc, "腾讯"))

    try:
        df = _call_with_retries(
            _call_with_timeout, ak.stock_bid_ask_em, 12.0, symbol=symbol, attempts=1
        )
        mapping = dict(zip(df["item"].astype(str), df["value"]))
        return {
            "ok": True,
            "data": mapping,
            "source": "东方财富",
            "error": "；".join(errors),
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(_human_error(exc, "东方财富"))

    return {
        "ok": False,
        "data": {},
        "source": "",
        "error": "；".join(errors),
    }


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


def _exchange_prefix(symbol: str) -> str:
    """把 6 位代码转成腾讯/新浪接口需要的 sh/sz/bj 前缀。"""
    if symbol.startswith("920"):  # 北交所新代码段
        return "bj" + symbol
    if symbol.startswith(("5", "6", "9")):  # 沪市股票 / ETF / B 股
        return "sh" + symbol
    if symbol.startswith(("4", "8")):  # 北交所
        return "bj" + symbol
    return "sz" + symbol


def _canonicalize_fallback(raw: pd.DataFrame, source: str) -> pd.DataFrame:
    """把腾讯/新浪的英文列整理成东方财富的中文列，并统一单位。"""
    df = raw.copy()
    rename = {
        "date": "日期", "open": "开盘", "close": "收盘", "high": "最高",
        "low": "最低", "volume": "成交量", "amount": "成交额", "turnover": "换手率",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    needed = ["日期", "开盘", "收盘", "最高", "最低", "成交量"]
    if any(col not in df.columns for col in needed):
        raise ValueError(f"{source}返回字段不完整：{list(df.columns)}")
    # 腾讯/新浪成交量单位是“股”，统一成“手”（1 手 = 100 股）
    df["成交量"] = pd.to_numeric(df["成交量"], errors="coerce") / 100.0
    if "成交额" in df.columns:
        df["成交额"] = pd.to_numeric(df["成交额"], errors="coerce")
    if "换手率" in df.columns:
        # 腾讯/新浪的换手率是小数（0.0032），统一成百分数（0.32）
        df["换手率"] = pd.to_numeric(df["换手率"], errors="coerce") * 100.0
    return df


def _cache_path(symbol: str, adjust: str) -> Path:
    return CACHE_DIR / f"history_{symbol}_{adjust or 'none'}.csv"


def _read_cached_history(symbol: str, adjust: str) -> Optional[pd.DataFrame]:
    path = _cache_path(symbol, adjust)
    if not path.exists():
        return None
    try:
        df = pd.read_csv(path)
        return df if not df.empty else None
    except Exception:  # noqa: BLE001
        return None


def _write_cached_history(symbol: str, adjust: str, df: pd.DataFrame) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        df.to_csv(_cache_path(symbol, adjust), index=False)
    except Exception:  # noqa: BLE001
        pass


@st.cache_data(ttl=HISTORY_TTL_SECONDS, show_spinner=False)
def _fetch_history(symbol: str, start_date: str, end_date: str, adjust: str) -> Dict[str, Any]:
    """日线历史行情：腾讯 -> 东方财富 -> 新浪 -> 本地缓存。"""
    errors: List[str] = []
    prefix = _exchange_prefix(symbol)

    # 1) 腾讯（主数据源，当前 IP 下比东方财富稳定）
    try:
        df = _call_with_retries(
            _call_with_timeout,
            ak.stock_zh_a_hist_tx,
            20.0,
            symbol=prefix,
            start_date=start_date,
            end_date=end_date,
            adjust=adjust,
            attempts=1,
        )
        if df is not None and not df.empty:
            df = _canonicalize_fallback(df, "腾讯")
            _write_cached_history(symbol, adjust, df)
            return {"ok": True, "data": df, "source": "腾讯", "error": ""}
        errors.append("腾讯：未返回数据")
    except Exception as exc:  # noqa: BLE001
        errors.append(_human_error(exc, "腾讯"))

    # 2) 东方财富（备用源，字段最全）
    try:
        df = _call_with_retries(
            _call_with_timeout,
            ak.stock_zh_a_hist,
            20.0,
            symbol=symbol,
            period="daily",
            start_date=start_date,
            end_date=end_date,
            adjust=adjust,
            attempts=1,
        )
        if df is not None and not df.empty:
            _write_cached_history(symbol, adjust, df)
            return {
                "ok": True,
                "data": df,
                "source": "东方财富",
                "error": "；".join(errors),
            }
        errors.append("东方财富：未返回数据")
    except Exception as exc:  # noqa: BLE001
        errors.append(_human_error(exc, "东方财富"))

    # 3) 新浪（第二备用源）
    try:
        df = _call_with_retries(
            _call_with_timeout,
            ak.stock_zh_a_daily,
            20.0,
            symbol=prefix,
            start_date=start_date,
            end_date=end_date,
            adjust=adjust,
            attempts=1,
        )
        if df is not None and not df.empty:
            df = _canonicalize_fallback(df, "新浪")
            _write_cached_history(symbol, adjust, df)
            return {
                "ok": True,
                "data": df,
                "source": "新浪",
                "error": "；".join(errors),
            }
        errors.append("新浪：未返回数据")
    except Exception as exc:  # noqa: BLE001
        errors.append(_human_error(exc, "新浪"))

    # 4) 本地缓存兜底（离线也能看）
    cached = _read_cached_history(symbol, adjust)
    if cached is not None:
        return {
            "ok": True,
            "data": cached,
            "source": "本地缓存",
            "error": "在线数据源暂不可用：" + "；".join(errors),
        }

    return {
        "ok": False,
        "data": pd.DataFrame(),
        "source": "",
        "error": "；".join(errors),
    }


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
    """分时缓存：交易中 30 秒刷新；午休/收盘只取一次 11:30 / 15:00 数据。"""
    key = f"{symbol}|{days}"
    cache = st.session_state.setdefault("_intraday_cache", {})
    now = datetime.now()
    phase = _monitor_phase(now)
    today = now.strftime("%Y-%m-%d")
    entry = cache.get(key)
    if entry and entry.get("session") != today:
        entry = None

    def _store(df: pd.DataFrame) -> pd.DataFrame:
        cache[key] = {"ts": now, "df": df, "session": today}
        return df

    if phase == "交易中":
        if entry and (now - entry["ts"]).total_seconds() < 30:
            return entry["df"]
        return _store(_fetch_intraday(symbol, days))
    if phase == "午休":
        if entry and entry.get("lunch_done"):
            return entry["df"]
        df = _store(_fetch_intraday(symbol, days))
        cache[key]["lunch_done"] = True
        return df
    if phase == "已收盘":
        if entry and entry.get("close_done"):
            return entry["df"]
        df = _store(_fetch_intraday(symbol, days))
        cache[key]["close_done"] = True
        return df
    if entry:
        return entry["df"]
    return _store(_fetch_intraday(symbol, days))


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
        import margin_data as _md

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


# ---------------------------------------------------------------------------
# 数据层：A 股代码/名称搜索
# ---------------------------------------------------------------------------
STOCK_UNIVERSE_CACHE = PORTFOLIO_DIR / "stock_universe.csv"
STOCK_UNIVERSE_TTL = 10 * 86400


def _name_initials(name: str) -> str:
    """中文名拼音首字母 + 名称里的英文字母，例如 日出东方 -> rcdf，芯片ETF -> xpetf。"""
    text = str(name or "").strip()
    if not text:
        return ""
    pinyin_part = ""
    if PYPINYIN_AVAILABLE and lazy_pinyin is not None and PinyinStyle is not None:
        try:
            pinyin_part = "".join(
                lazy_pinyin(text, style=PinyinStyle.FIRST_LETTER, errors="ignore")
            ).lower()
        except Exception:  # noqa: BLE001
            pinyin_part = ""
    ascii_part = "".join(re.findall(r"[A-Za-z]", text)).lower()
    return pinyin_part + ascii_part


def _fetch_stock_universe() -> pd.DataFrame:
    """股票 + ETF 代码/名称对照表。"""
    frames: List[pd.DataFrame] = []
    stocks = ak.stock_info_a_code_name()
    if stocks is not None and not stocks.empty:
        code_col = "code" if "code" in stocks.columns else stocks.columns[0]
        name_col = "name" if "name" in stocks.columns else stocks.columns[1]
        frames.append(pd.DataFrame({
            "代码": stocks[code_col].astype(str).str.zfill(6),
            "名称": stocks[name_col].astype(str).str.strip(),
            "类型": "股票",
        }))
    etfs = ak.fund_etf_category_sina(symbol="ETF基金")
    if etfs is not None and not etfs.empty:
        codes = (
            etfs["代码"].astype(str).str.strip()
            .str.replace(r"^(sh|sz|bj)", "", regex=True, case=False)
        )
        frames.append(pd.DataFrame({
            "代码": codes.str.zfill(6),
            "名称": etfs["名称"].astype(str).str.strip(),
            "类型": "ETF",
        }))
    if not frames:
        return pd.DataFrame(columns=["代码", "名称", "类型", "首字母"])
    out = pd.concat(frames, ignore_index=True)
    out = out[out["代码"].str.fullmatch(r"\d{6}", na=False)]
    out = out.drop_duplicates("代码").sort_values(["类型", "代码"]).reset_index(drop=True)
    out["首字母"] = out["名称"].map(_name_initials)
    return out


def _with_initials(df: pd.DataFrame, path: Optional[Path] = None) -> pd.DataFrame:
    if "首字母" not in df.columns:
        df = df.copy()
        df["首字母"] = df["名称"].map(_name_initials)
        if path is not None:
            try:
                df.to_csv(path, index=False, encoding="utf-8-sig")
            except Exception:  # noqa: BLE001
                pass
    return df


def _stock_universe() -> pd.DataFrame:
    """本地对照表缓存 10 天；过期才刷新，刷新成功才替换。"""
    path = STOCK_UNIVERSE_CACHE
    if path.exists():
        try:
            if time.time() - path.stat().st_mtime < STOCK_UNIVERSE_TTL:
                return _with_initials(pd.read_csv(path, dtype={"代码": str}), path)
        except Exception:  # noqa: BLE001
            pass
    try:
        fresh = _fetch_stock_universe()
        if fresh.empty:
            raise DataUnavailable("股票/ETF 对照表为空")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fresh.to_csv(tmp, index=False, encoding="utf-8-sig")
        os.replace(tmp, path)
        return fresh
    except Exception:  # noqa: BLE001
        if path.exists():
            try:
                return _with_initials(pd.read_csv(path, dtype={"代码": str}), path)
            except Exception:  # noqa: BLE001
                pass
        return pd.DataFrame(columns=["代码", "名称", "类型", "首字母"])


def _stock_search_suggestions(term: str) -> List[Tuple[str, str]]:
    """搜索联想：空输入显示持仓/自选，输入后匹配股票或 ETF。"""
    term = (term or "").strip()
    df, _ = load_portfolio()
    local: List[Tuple[str, str, bool]] = []
    for _, row in df.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        name = str(row.get("名称") or code).strip()
        raw_watch = row.get("自选")
        is_watch = bool(raw_watch) if not pd.isna(raw_watch) else False
        local.append((code, name, is_watch))

    if not term:
        ordered = sorted(local, key=lambda x: (x[2], x[1]))
        return [
            (f"{'自选' if watch else '持仓'} · {name} {code}", code)
            for code, name, watch in ordered[:30]
        ]

    q = term.lower()
    results: List[Tuple[str, str]] = []
    seen = set()
    for code, name, watch in local:
        initials = _name_initials(name)
        if code.startswith(term) or q in name.lower() or (initials and q in initials):
            results.append((f"{'自选' if watch else '持仓'} · {name} {code}", code))
            seen.add(code)
    universe = _stock_universe()
    for _, row in universe.iterrows():
        code = str(row.get("代码", ""))
        name = str(row.get("名称", ""))
        initials = str(row.get("首字母", "") or "")
        if not code or code in seen:
            continue
        if code.startswith(term) or q in name.lower() or (initials and q in initials):
            kind = str(row.get("类型", "股票") or "股票")
            results.append((f"{kind} · {name} {code}", code))
            seen.add(code)
        if len(results) >= 20:
            break
    if not results and re.fullmatch(r"\d{6}", term):
        results.append((f"使用代码 {term}", term))
    return results[:20]


# ---------------------------------------------------------------------------
# 数据层：本地持仓
# ---------------------------------------------------------------------------
PORTFOLIO_COLUMNS = [
    "代码", "名称", "持仓数量", "可用数量", "成本价", "现价", "市值",
    "浮动盈亏", "盈亏比例", "资产类型", "板块", "备注", "自选",
]


def _empty_portfolio() -> pd.DataFrame:
    return pd.DataFrame(columns=PORTFOLIO_COLUMNS)


def _clean_stock_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text in ("", "NAN", "NONE", "-", "--"):
        return ""
    text = re.sub(r"\.0$", "", text)
    text = re.sub(r"^(SH|SZ|BJ)[.:]?", "", text)
    text = re.sub(r"[.](SH|SZ|BJ)$", "", text)
    if re.fullmatch(r"\d{1,6}", text):
        return text.zfill(6)
    return ""


def normalize_portfolio(df: pd.DataFrame) -> pd.DataFrame:
    """清洗持仓表，并补齐市值/浮盈/盈亏比例。"""
    out = df.copy()
    for col in PORTFOLIO_COLUMNS:
        if col not in out.columns:
            out[col] = ""
    out["代码"] = out["代码"].map(_clean_stock_code)
    out["名称"] = out["名称"].fillna("").astype(str).str.strip()
    out["资产类型"] = out["资产类型"].fillna("").astype(str).str.strip()
    out.loc[out["资产类型"] == "", "资产类型"] = "股票"
    out["板块"] = out["板块"].fillna("—").astype(str).str.strip()
    out.loc[out["板块"] == "", "板块"] = "—"
    out["备注"] = out["备注"].fillna("").astype(str).str.strip()

    for col in ("持仓数量", "可用数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out["可用数量"] = out["可用数量"].fillna(out["持仓数量"])
    out.loc[out["名称"] == "", "名称"] = out["代码"]
    explicit_watch = (
        out["自选"].astype(str).str.strip().str.lower()
        .isin(["true", "1", "是", "自选", "yes"])
    )
    out["自选"] = explicit_watch | (out["持仓数量"].fillna(0) <= 0)

    out["市值"] = out["市值"].fillna(out["持仓数量"] * out["现价"])
    out["浮动盈亏"] = out["浮动盈亏"].fillna(
        out["市值"] - out["持仓数量"] * out["成本价"]
    )
    cost_value = out["持仓数量"] * out["成本价"]
    out["盈亏比例"] = out["盈亏比例"].fillna(
        out["浮动盈亏"] / cost_value.replace(0, np.nan) * 100
    )
    # 已清仓（数量为 0）的行只保留自选属性，市值/浮盈亏不能继续计入组合统计
    zero_qty = out["持仓数量"].fillna(0) <= 0
    for col in ("市值", "浮动盈亏", "盈亏比例"):
        out.loc[zero_qty, col] = 0.0
    out = out[(out["名称"] != "") | (out["代码"] != "")].copy()
    out = out.sort_values("市值", ascending=False, na_position="last")
    return out.reset_index(drop=True)


def load_portfolio() -> Tuple[pd.DataFrame, Dict[str, Any]]:
    if not PORTFOLIO_CSV.exists():
        return _empty_portfolio(), {}
    try:
        df = pd.read_csv(PORTFOLIO_CSV, dtype={"代码": str})
    except Exception:  # noqa: BLE001
        return _empty_portfolio(), {}
    meta: Dict[str, Any] = {}
    if PORTFOLIO_META.exists():
        try:
            meta = json.loads(PORTFOLIO_META.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            meta = {}
    return normalize_portfolio(df), meta


def load_trade_log() -> pd.DataFrame:
    """读取本地成交记录。"""
    columns = ["日期", "代码", "名称", "方向", "价格", "数量", "金额", "实现盈亏", "备注"]
    if not TRADE_LOG_CSV.exists():
        return pd.DataFrame(columns=columns)
    try:
        df = pd.read_csv(TRADE_LOG_CSV, dtype={"代码": str})
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=columns)
    for col in columns:
        if col not in df.columns:
            df[col] = ""
    df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
    for col in ["价格", "数量", "金额", "实现盈亏"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["日期"])


def save_portfolio(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    PORTFOLIO_DIR.mkdir(parents=True, exist_ok=True)
    normalize_portfolio(df).to_csv(PORTFOLIO_CSV, index=False, encoding="utf-8")
    PORTFOLIO_META.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def portfolio_summary(df: pd.DataFrame, meta: Dict[str, Any]) -> Dict[str, Any]:
    market_value = float(df["市值"].fillna(0).sum())
    computed_cost = float((df["持仓数量"].fillna(0) * df["成本价"].fillna(0)).sum())
    # 券商页面展示的浮动盈亏可能因成本价四舍五入与“市值-成本”略有差异；
    # 优先采用持仓文件里的浮动盈亏合计，保证与券商口径一致。
    if df["浮动盈亏"].notna().any():
        floating_pnl = float(df["浮动盈亏"].fillna(0).sum())
        cost_value = market_value - floating_pnl
    else:
        cost_value = computed_cost
        floating_pnl = market_value - cost_value
    cash = _safe_float(meta.get("available_cash")) or 0.0
    other_assets = _safe_float(meta.get("other_assets"))
    if other_assets is None:
        total_assets = _safe_float(meta.get("total_assets")) or (market_value + cash)
        other_assets = max(total_assets - market_value - cash, 0.0)
    total_assets = market_value + cash + other_assets

    weights = (
        df["市值"].fillna(0) / market_value * 100 if market_value else pd.Series(dtype=float)
    )
    top1 = float(weights.max()) if len(weights) else 0.0
    top3 = float(weights.nlargest(3).sum()) if len(weights) else 0.0
    hhi = float(((weights / 100) ** 2).sum()) if len(weights) else 0.0

    sector = (
        df.assign(_w=df["市值"].fillna(0))
        .groupby("板块")["_w"].sum()
        .sort_values(ascending=False)
    )
    sector_pct = sector / market_value * 100 if market_value else sector * 0

    return {
        "market_value": market_value,
        "cost_value": cost_value,
        "floating_pnl": floating_pnl,
        "floating_pnl_pct": floating_pnl / cost_value * 100 if cost_value else None,
        "cash": cash,
        "other_assets": other_assets,
        "total_assets": total_assets,
        "position_ratio": market_value / total_assets * 100 if total_assets else None,
        "top1": top1,
        "top3": top3,
        "hhi": hhi,
        "weights": weights,
        "sector_pct": sector_pct,
        "day_pnl": _safe_float(meta.get("day_pnl")),
        "day_pnl_pct": _safe_float(meta.get("day_pnl_pct")),
        "as_of": str(meta.get("as_of") or "—"),
        "source": str(meta.get("source") or "本地持仓文件"),
    }


def load_market_data(symbol: str, lookback: int, adjust: str) -> Tuple[Dict[str, Any], pd.DataFrame, List[str]]:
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
    history_payload = _fetch_history(symbol, start, end, adjust)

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
            metrics["v2"] = sig2.evaluate(
                df, len(df) - 1, code=symbol, base_fn=evaluate_trade_signal
            )
        except Exception:  # noqa: BLE001
            metrics["v2"] = None
    if stg is not None:
        try:
            metrics["mr"] = stg.build_mr_signals(df)[-1]
        except Exception:  # noqa: BLE001
            metrics["mr"] = None
    return metrics, df, warnings


# ---------------------------------------------------------------------------
# 指标层（纯函数，无 Streamlit 依赖）
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# 格式化工具
# ---------------------------------------------------------------------------
def _fmt_price(v: Any, digits: int = 2) -> str:
    f = _safe_float(v)
    return f"{f:,.{digits}f}" if f is not None else "—"


def _fmt_pct(v: Any, digits: int = 2, signed: bool = True) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    return f"{f:+.{digits}f}%" if signed else f"{f:.{digits}f}%"


def _fmt_amount(v: Any) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    if f >= 1e8:
        return f"{f / 1e8:,.2f} 亿"
    if f >= 1e4:
        return f"{f / 1e4:,.2f} 万"
    return f"{f:,.0f}"


def _fmt_volume(v: Any) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    if f >= 1e4:
        return f"{f / 1e4:,.2f} 万手"
    return f"{f:,.0f} 手"


def _tone(v: Optional[float]) -> str:
    if v is None:
        return "flat"
    return "up" if v > 0 else ("down" if v < 0 else "flat")


# ---------------------------------------------------------------------------
# UI：侧边栏
# ---------------------------------------------------------------------------
def _secret_value(key: str) -> str:
    """读取 .streamlit/secrets.toml；文件不存在时安静返回空串。"""
    try:
        return str(st.secrets.get(key, "") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _save_ai_secrets(api_key: str, base_url: str, model: str) -> None:
    """把接口设置写回 .streamlit/secrets.toml，保留其他配置。"""
    path = Path(__file__).resolve().parent / ".streamlit" / "secrets.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: List[str] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(
                r"\s*(AI_API_KEY|DEEPSEEK_API_KEY|OPENAI_API_KEY|AI_BASE_URL|AI_MODEL)\s*=",
                line,
            ):
                continue
            lines.append(line)
    def _esc(value: str) -> str:
        return str(value).replace("\\", "\\\\").replace('"', '\\"')
    lines.extend([
        f'AI_API_KEY = "{_esc(api_key)}"',
        f'AI_BASE_URL = "{_esc(base_url)}"',
        f'AI_MODEL = "{_esc(model)}"',
    ])
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _env_api_key() -> str:
    return (
        _secret_value("AI_API_KEY")
        or _secret_value("DEEPSEEK_API_KEY")
        or os.getenv("AI_API_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()


@st.fragment
def _render_main_stock_searchbox(
    current_symbol: str, default_value: Optional[str] = None
) -> None:
    def _on_submit(value: Any) -> None:
        st.session_state["symbol_input"] = str(value).strip()
        st.session_state["page_mode"] = ""
        st.session_state["bulk_view"] = ""
        st.rerun(scope="app")

    st_searchbox(
        _stock_search_suggestions,
        placeholder="持仓 / 自选，输入代码或名称",
        label="股票 / ETF",
        default=default_value,
        default_options=_stock_search_suggestions(""),
        key="stock_searchbox",
        clear_on_submit=False,
        edit_after_submit="option",
        debounce=500,
        min_execution_time=0,
        style_absolute=False,
        rerun_scope="fragment",
        submit_function=_on_submit,
        help="输入代码前几位或中文名，点联想结果切换。",
    )
    st.markdown("<div style='height: 18px;'></div>", unsafe_allow_html=True)


def _render_add_stock_searchbox() -> None:
    def _on_submit(value: Any) -> None:
        st.session_state["add_selected_code"] = str(value).strip()
        st.rerun(scope="app")

    selected = st_searchbox(
        _stock_search_suggestions,
        placeholder="输入代码或名称",
        label="新增股票 / ETF",
        default=None,
        default_options=_stock_search_suggestions(""),
        key="add_stock_searchbox",
        clear_on_submit=False,
        edit_after_submit="option",
        debounce=300,
        min_execution_time=0,
        style_absolute=True,
        rerun_scope="app",
        submit_function=_on_submit,
    )
    if selected:
        st.session_state["add_selected_code"] = str(selected).strip()
    st.markdown("<div style='height: 6px;'></div>", unsafe_allow_html=True)


def render_sidebar() -> Dict[str, Any]:
    with st.sidebar:
        page = "单股看盘"
        if page == "单股看盘":
            st.header("⚙️ 看盘设置")

            if "symbol_input" not in st.session_state:
                holdings_default, _ = load_portfolio()
                default_code = ""
                if not holdings_default.empty:
                    pool = holdings_default
                    if "自选" in holdings_default.columns:
                        held = holdings_default[~holdings_default["自选"].fillna(False)]
                        if not held.empty:
                            pool = held
                    if not pool.empty:
                        default_code = _clean_stock_code(pool.iloc[0].get("代码"))
                st.session_state["symbol_input"] = default_code or DEFAULT_SYMBOL

            current_symbol = str(st.session_state.get("symbol_input", DEFAULT_SYMBOL)).strip()
            bulk_active = st.session_state.get("bulk_view") in ("holdings", "watchlist")
            if bulk_active:
                if not st.session_state.get("_bulk_searchbox_cleared"):
                    st.session_state.pop("stock_searchbox", None)
                    st.session_state["_bulk_searchbox_cleared"] = True
            else:
                st.session_state["_bulk_searchbox_cleared"] = False
            if SEARCHBOX_AVAILABLE:
                _render_main_stock_searchbox(
                    current_symbol, None if bulk_active else current_symbol
                )
            else:
                fallback = st.text_input(
                    "A 股代码（搜索组件不可用）",
                    value=current_symbol,
                    key="symbol_input_fallback",
                )
                st.session_state["symbol_input"] = fallback.strip()

            raw_symbol = str(st.session_state.get("symbol_input", DEFAULT_SYMBOL)).strip()
            lookback = st.slider(
                "图表交易日数",
                min_value=LOOKBACK_MIN,
                max_value=LOOKBACK_MAX,
                value=LOOKBACK_DEFAULT,
                step=LOOKBACK_STEP,
            )
            adjust_label = st.selectbox("复权方式", list(ADJUST_MAP.keys()), index=0)
            fallback_period = st.session_state.pop("_chart_period_fallback", None)
            if fallback_period:
                st.session_state["chart_period"] = fallback_period
            fallback_notice = st.session_state.pop("_chart_period_notice", "")
            if fallback_notice:
                st.warning(fallback_notice)
            period = st.radio(
                "图表周期",
                ["1日", "5日", "日线", "周线", "月线"],
                index=0,
                horizontal=True,
                key="chart_period",
                help="1日/5日为分时图；日线/周线/月线为 K 线图。行情快照缓存 30 秒；日线/周线/月线缓存 1 天，可点上方按钮手动刷新。",
            )

            st.divider()
            nav_cols = st.columns(3)
            if nav_cols[0].button("交易", width="stretch", key="nav_trade_btn"):
                st.session_state["page_mode"] = "portfolio"
                st.session_state["bulk_view"] = ""
                st.rerun()
            if nav_cols[1].button("持仓", width="stretch", key="nav_holdings_btn"):
                st.session_state["page_mode"] = ""
                st.session_state["bulk_view"] = "holdings"
                st.rerun()
            if nav_cols[2].button("自选", width="stretch", key="nav_watchlist_btn"):
                st.session_state["page_mode"] = ""
                st.session_state["bulk_view"] = "watchlist"
                st.rerun()
            st.selectbox(
                "自动刷新",
                ["关闭", "30秒", "60秒", "120秒"],
                index=2,
                key="auto_refresh_choice",
                help="交易时段内按选择间隔自动刷新当前页面；非交易时段不轮询。",
            )

            st.checkbox(
                "K线滚轮缩放（可能卡）",
                key="kline_wheel_zoom",
                help="默认关闭，用鼠标拖拽框选区间缩放；开启后可用滚轮。",
            )
            st.checkbox(
                "批量K线缩放重算Y（较卡）",
                key="bulk_k_autoscale",
                help="关闭时批量页缩放更流畅，但Y轴保持全区间；单股页始终自适应。",
            )

            _render_monitor_start()

            with st.expander("📥 持仓导入 / 修改", expanded=False):
                _render_portfolio_update_sidebar()

            with st.expander("🔔 监控设置", expanded=False):
                _render_monitor_settings()

        st.header("🤖 AI 设置")

        engine_choice = st.radio(
            "分析引擎",
            ["自动（优先大模型）", "仅本地规则"],
            index=0,
            horizontal=True,
            help="自动模式下：配置了 API Key 就用大模型，否则自动回退本地规则。",
        )

        env_key = _env_api_key()
        with st.expander("大模型接口（可选）", expanded=not bool(env_key)):
            api_key = st.text_input(
                "API Key",
                value=env_key,
                type="password",
                help="已自动读取 secrets.toml / 环境变量；可直接修改后保存。",
            )
            if env_key:
                st.caption("已加载现有 API Key，可直接查看/编辑并保存。")
            else:
                st.caption("当前未配置 API Key。")
            base_url = st.text_input(
                "Base URL",
                value=(_secret_value("AI_BASE_URL") or os.getenv("AI_BASE_URL")
                       or os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL),
                help="OpenAI 兼容接口地址，默认 DeepSeek。",
            )
            model = st.text_input(
                "模型",
                value=_secret_value("AI_MODEL") or os.getenv("AI_MODEL") or DEFAULT_MODEL,
            )
            if st.button("保存接口设置", key="save_ai_settings", width="stretch"):
                try:
                    _save_ai_secrets(api_key, base_url, model)
                    st.success("已保存到 .streamlit/secrets.toml，重启后仍生效。")
                except Exception as exc:  # noqa: BLE001
                    st.error("保存失败：" + _human_error(exc))

        effective_key = api_key.strip() or env_key
        if effective_key:
            st.success("✅ 已配置 API Key，将调用大模型。", icon="🔑")
        else:
            st.info("🧠 未配置 API Key，将使用本地规则引擎。", icon="💡")

        st.divider()
        st.caption(
            "数据源：AkShare（腾讯 / 东方财富 / 新浪）\n\n"
            "⚠️ 仅供学习研究，不构成投资建议。"
        )

    return {
        "page": page,
        "raw_symbol": raw_symbol,
        "lookback": lookback,
        "adjust": ADJUST_MAP[adjust_label],
        "adjust_label": adjust_label,
        "period": period,
        "engine_choice": engine_choice,
        "api_key": effective_key,
        "base_url": base_url.strip().rstrip("/"),
        "model": model.strip(),
    }


def normalize_symbol(raw: str) -> str:
    """规范化股票代码：去除 SH/SZ/BJ 前缀、.SH 后缀与空格。"""
    s = re.sub(r"\s+", "", raw).upper()
    s = re.sub(r"^(SH|SZ|BJ)[.:]?", "", s)
    s = re.sub(r"[.](SH|SZ|BJ)$", "", s)
    s = re.sub(r"^0*(\d{6})$", r"\1", s)
    if not re.fullmatch(r"\d{6}", s):
        raise ValueError("请输入 6 位 A 股代码，例如 600519、000001、300750。")
    return s


# ---------------------------------------------------------------------------
# UI：指标卡与信号
# ---------------------------------------------------------------------------
def inject_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1400px;}
        [data-testid="stAppDeployButton"] {display: none !important;}
        .metrics-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 0.7rem;
            margin: 0.4rem 0 0.8rem 0;
        }
        .metric-card {
            border: 1px solid rgba(128,128,128,0.22);
            border-radius: 12px;
            padding: 0.7rem 0.85rem;
            background: rgba(128,128,128,0.05);
            min-height: 86px;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }
        .quote-strip {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(105px, 1fr));
            gap: 0.2rem 0.9rem;
            margin: 0.2rem 0 0.6rem 0;
            font-size: 0.8rem;
        }
        .quote-strip .item {
            display: flex; justify-content: space-between; gap: 0.35rem;
            border-bottom: 1px solid rgba(128,128,128,0.12);
            padding: 0.18rem 0;
        }
        .quote-strip .k {opacity: 0.6; white-space: nowrap;}
        .quote-strip .v {font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;}
        .quote-strip .up {color: #e5484d;}
        .quote-strip .down {color: #16a34a;}
        .metric-card .label {font-size: 0.8rem; opacity: 0.7; margin-bottom: 0.2rem;}
        .metric-card .value {font-size: 1.25rem; font-weight: 700; font-variant-numeric: tabular-nums;}
        .metric-card .sub {font-size: 0.78rem; opacity: 0.65; margin-top: 0.15rem;}
        .tone-up {color: #e5484d;}
        .tone-down {color: #16a34a;}
        .tone-flat {color: inherit;}
        .chips {display: flex; flex-wrap: wrap; gap: 0.45rem; margin: 0.2rem 0 0.6rem 0;}
        .chip {
            font-size: 0.8rem; padding: 0.28rem 0.6rem; border-radius: 999px;
            border: 1px solid rgba(128,128,128,0.3); background: rgba(128,128,128,0.06);
        }
        .chip.bull {color: #e5484d; border-color: rgba(229,72,77,0.4); background: rgba(229,72,77,0.08);}
        .chip.bear {color: #16a34a; border-color: rgba(22,163,74,0.4); background: rgba(22,163,74,0.08);}
        .chip.warn {color: #d97706; border-color: rgba(217,119,6,0.4); background: rgba(217,119,6,0.08);}
        .chip.neutral {opacity: 0.85;}
        .holdings-wrap {overflow-x: auto; margin: 0.3rem 0 0.4rem 0;}
        .holdings-app {width: 100%; min-width: 780px; border-collapse: collapse; font-size: 0.86rem;}
        .holdings-app th {
            text-align: right; font-weight: 600; opacity: 0.7;
            padding: 8px 10px; border-bottom: 1px solid rgba(128,128,128,0.28);
            white-space: nowrap;
        }
        .holdings-app th:first-child {text-align: left;}
        .holdings-app td {
            padding: 9px 10px; border-bottom: 1px solid rgba(128,128,128,0.12);
            text-align: right; vertical-align: middle; white-space: nowrap;
        }
        .holdings-app td.name {text-align: left;}
        .holdings-app tr:hover {background: rgba(128,128,128,0.06);}
        .holdings-app .n {font-weight: 600; font-size: 0.95rem;}
        .holdings-app .s {font-size: 0.75rem; opacity: 0.65; margin-top: 2px;}
        .holdings-app .v {font-variant-numeric: tabular-nums; font-weight: 600;}
        .holdings-app .up .v, .holdings-app .up .s {color: #e5484d;}
        .holdings-app .down .v, .holdings-app .down .s {color: #16a34a;}
        .holdings-app a.stock-link {color: inherit; text-decoration: none; display: block;}
        .holdings-app a.stock-link:hover .n {color: #3b82f6; text-decoration: underline;}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _metric_card(label: str, value: str, sub: str = "", tone: str = "flat") -> str:
    return (
        f'<div class="metric-card"><div class="label">{html.escape(label)}</div>'
        f'<div class="value tone-{tone}">{html.escape(value)}</div>'
        f'<div class="sub">{html.escape(sub)}</div></div>'
    )


def render_metrics(metrics: Dict[str, Any]) -> None:
    price = metrics["price"]
    change_pct = metrics["change_pct"]
    change = metrics["change"]
    cards = [
        _metric_card(
            "最新价",
            f"¥{_fmt_price(price)}",
            f"涨跌 {_fmt_price(change)} · 昨收 {_fmt_price(metrics['prev_close'])}",
            _tone(change_pct),
        ),
        _metric_card(
            "涨跌幅",
            _fmt_pct(change_pct),
            "较昨收",
            _tone(change_pct),
        ),
        _metric_card(
            "成交量",
            _fmt_volume(metrics["volume_hand"]),
            "今开 " + _fmt_price(metrics["open"]) if metrics["open"] else "—",
            "flat",
        ),
        _metric_card(
            "换手率",
            _fmt_pct(metrics["turnover"], signed=False),
            "量比 " + _fmt_price(metrics["volume_ratio"], 2),
            "flat",
        ),
        _metric_card(
            "成交额",
            _fmt_amount(metrics["amount"]),
            "最高 " + _fmt_price(metrics["high"]) + " · 最低 " + _fmt_price(metrics["low"]),
            "flat",
        ),
        _metric_card(
            "20日位置",
            _fmt_price(metrics["pos20"], 1) + "%" if metrics["pos20"] is not None else "—",
            "区间 " + _fmt_price(metrics["low20"]) + " ~ " + _fmt_price(metrics["high20"]),
            _tone(metrics["pos20"]),
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)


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


def render_signals(signals: List[Tuple[str, str]]) -> None:
    chips = "".join(f'<span class="chip {tone}">{html.escape(label)}</span>' for label, tone in signals)
    st.markdown(f'<div class="chips">{chips}</div>', unsafe_allow_html=True)


def render_indicator_cards(metrics: Dict[str, Any]) -> None:
    rsi = _safe_float(metrics.get("rsi14"))
    if rsi is None:
        rsi_zone = "—"
    elif rsi >= 70:
        rsi_zone = "超买区"
    elif rsi <= 30:
        rsi_zone = "超卖区"
    else:
        rsi_zone = "中性区"
    cards = [
        _metric_card(
            "MA5",
            _fmt_price(metrics["ma5"]),
            "偏离 " + _fmt_pct(metrics["price_vs_ma5"]),
            _tone(metrics["price_vs_ma5"]),
        ),
        _metric_card(
            "MA20",
            _fmt_price(metrics["ma20"]),
            "偏离 " + _fmt_pct(metrics["price_vs_ma20"]),
            _tone(metrics["price_vs_ma20"]),
        ),
        _metric_card(
            "MACD 柱",
            _fmt_price(metrics["macd"], 3),
            f"DIF {_fmt_price(metrics['dif'], 3)} · DEA {_fmt_price(metrics['dea'], 3)}",
            _tone(metrics["macd"]),
        ),
        _metric_card(
            "RSI14",
            _fmt_price(metrics["rsi14"], 1),
            rsi_zone,
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)


def ve_trend_down(v2: Dict[str, Any]) -> bool:
    return any("中长期下降" in str(x) for x in (v2.get("vetoes") or []))


def render_trade_signal(metrics: Dict[str, Any]) -> None:
    sig = evaluate_trade_signal(
        metrics.get("price"),
        metrics.get("ma5"),
        metrics.get("ma20"),
        metrics.get("dif"),
        metrics.get("dea"),
        metrics.get("macd"),
        metrics.get("rsi14"),
        metrics.get("change_pct"),
        metrics.get("volume_ratio"),
        metrics.get("high20"),
        metrics.get("low20"),
    )
    v2 = metrics.get("v2") or {}
    color_map = {
        "买点信号": "#e5484d",
        "偏多观察": "#e5484d",
        "卖点信号": "#16a34a",
        "偏空观察": "#16a34a",
    }

    if v2:
        final_signal = v2.get("signal") or sig["signal"]
        color = color_map.get(final_signal, "#9aa0a6")
        extras = [f"基准 {sig['score']:+d}"]
        if v2.get("position"):
            extras.append(f"建议仓位 {v2['position'] * 100:.1f}%（占总资金）")
        if v2.get("stop_loss"):
            extras.append(f"止损 {v2['stop_loss']:.3f}")
        if v2.get("strength") is not None:
            extras.append(f"信号分 {v2['strength']}")
        if not v2.get("stop_loss") and v2.get("defensive_stop"):
            extras.append(f"防守位 {v2['defensive_stop']:.3f}（-{v2['defensive_pct']}%）")
        if v2.get("vol20") and v2.get("vol_scale") not in (None, 1.0):
            extras.append(f"波动率 {v2['vol20']:.0f}% → 仓位×{v2['vol_scale']:.2f}")
        st.markdown(
            f"**🧭 本地买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
            f"{html.escape(str(final_signal))}</span>"
            f"　<span style='opacity:.7'>{' · '.join(extras)}</span>",
            unsafe_allow_html=True,
        )
        regime_text = {
            "risk_on": "🟢 指数偏强，可正常做多",
            "neutral": "🟡 指数震荡，买点需更强信号",
            "risk_off": "🔴 指数走弱，买点降级、仓位压到 20% 内",
            "unknown": "⚪ 指数数据不可用",
        }.get(str(v2.get("regime")), "")
        if v2.get("regime") in ("risk_off", "neutral"):
            regime_text += "；中长期趋势：MA60 " + (
                "下行（禁止开新仓）" if ve_trend_down(v2) else "未确认"
            )
        if regime_text:
            st.caption(f"市场状态：{regime_text}")
        hist = v2.get("history")
        if hist:
            st.caption(
                f"同类分数历史（{hist.get('window') or '—'}，n={hist.get('n')}）："
                f"次日胜率 {hist.get('hit_rate')}% · 平均 {hist.get('avg_fwd'):+.2f}%"
            )
        if v2.get("invalidate"):
            st.caption(f"失效条件：{v2['invalidate']}")
        mr = metrics.get("mr") or {}
        if mr.get("signal") in ("买点信号", "卖点信号"):
            st.caption(
                f"🔄 均值回归（反转市用）：{mr['signal']}"
                f" · 止损 {mr.get('stop')} · 最多持有 {mr.get('time_stop')} 天"
            )
        if v2.get("vetoes"):
            if int(v2.get("score") or 0) > 0:
                st.warning("⛔ 买点熔断/否决：\n\n" + "\n".join(f"- {v}" for v in v2["vetoes"]))
            else:
                st.caption("⛔ 风险提示：" + "；".join(v2["vetoes"]))
        for warn in v2.get("warnings") or []:
            st.caption("⚠️ " + warn)
        if v2.get("reasons"):
            st.caption("；".join(v2["reasons"]))
        st.caption(
            "⚠️ v2 = 原规则 + 市场状态 / 跌停熔断 / 公告事件 / 相对强度门控；"
            "仓位按「单笔风险 1% ÷ 止损距离」估算，信号分是强度刻度而非概率；"
            "仅为规则输出，不构成投资建议。"
        )
        return

    color = color_map.get(sig["signal"], "#9aa0a6")
    st.markdown(
        f"**🧭 本地买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
        f"{html.escape(sig['signal'])}</span>"
        f"　<span style='opacity:.7'>评分 {sig['score']:+d}</span>",
        unsafe_allow_html=True,
    )
    if sig["reasons"]:
        st.caption("；".join(sig["reasons"]))
    st.caption("⚠️ 由 MA / MACD / RSI / 量能规则本地判断，仅供参考，不构成投资建议。")


def build_chart_figure(
    df: pd.DataFrame,
    metrics: Dict[str, Any],
    lookback: int,
    period: str = "日线",
    height: int = 900,
) -> go.Figure:
    """构造 K 线 + 成交量 + MACD 三栏图（纯函数，便于测试与移植）。"""
    chart_df = df.tail(lookback).copy()
    x = chart_df["日期"]
    vertical_spacing = 0.12 if height < 500 else 0.07

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=vertical_spacing,
        row_heights=[0.52, 0.18, 0.30],
        subplot_titles=(
            "",
            "成交量",
            "MACD(12,26,9)",
        ),
    )

    fig.add_trace(
        go.Candlestick(
            x=x, open=chart_df["开盘"], high=chart_df["最高"],
            low=chart_df["最低"], close=chart_df["收盘"],
            name={"日线": "日K", "周线": "周K", "月线": "月K"}.get(period, "日K"),
            increasing_line_color=UP_COLOR, increasing_fillcolor=UP_COLOR,
            decreasing_line_color=DOWN_COLOR, decreasing_fillcolor=DOWN_COLOR,
        ),
        row=1, col=1,
    )
    fig.add_trace(go.Scatter(x=x, y=chart_df["MA5"], name="MA5", line=dict(color=MA5_COLOR, width=1.4)), row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["MA20"], name="MA20", line=dict(color=MA20_COLOR, width=1.4)), row=1, col=1)

    vol_colors = [UP_COLOR if c >= o else DOWN_COLOR for c, o in zip(chart_df["收盘"], chart_df["开盘"])]
    fig.add_trace(
        go.Bar(x=x, y=chart_df["成交量"] / 1e4, name="成交量(万手)", marker_color=vol_colors, opacity=0.65),
        row=2, col=1,
    )

    macd_colors = [UP_COLOR if v >= 0 else DOWN_COLOR for v in chart_df["MACD"].fillna(0)]
    fig.add_trace(go.Bar(x=x, y=chart_df["MACD"], name="MACD 柱", marker_color=macd_colors), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["DIF"], name="DIF", line=dict(color=MA5_COLOR, width=1.2)), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["DEA"], name="DEA", line=dict(color=MA20_COLOR, width=1.2)), row=3, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.6)", row=3, col=1)

    fig.update_layout(
        template="plotly_white",
        height=height,
        hovermode="x unified",
        dragmode="zoom",
        margin=dict(l=70, r=20, t=80, b=50),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0),
        xaxis_rangeslider_visible=False,
        xaxis3=dict(title=dict(text="日期"), tickformat="%Y-%m-%d", nticks=8),
        plot_bgcolor="white",
        paper_bgcolor="white",
    )
    # 隐藏周末留白，让 K 线更紧凑
    date_start = chart_df["日期"].min()
    date_end = chart_df["日期"].max()
    fig.update_xaxes(
        range=[date_start, date_end],
        minallowed=date_start,
        maxallowed=date_end,
        fixedrange=False,
        rangebreaks=[dict(bounds=["sat", "mon"])],
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickfont=dict(size=10),
    )
    fig.update_yaxes(
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickfont=dict(size=10),
        fixedrange=True,
        autorange=True,
    )
    price_low = float(chart_df["最低"].min())
    price_high = float(chart_df["最高"].max())
    price_step = (price_high - price_low) / 4 if price_high > price_low else 0.01
    price_ticks = [price_low + price_step * i for i in range(5)]
    fig.update_yaxes(
        range=[price_low, price_high],
        autorange=False,
        fixedrange=True,
        tickmode="array",
        tickvals=price_ticks,
        ticktext=[f"{value:.2f}" for value in price_ticks],
        row=1,
        col=1,
    )
    volume_values = (chart_df["成交量"] / 1e4).fillna(0)
    fig.update_yaxes(
        range=[0, max(float(volume_values.max()) * 1.1, 1.0)],
        autorange=False,
        fixedrange=True,
        row=2,
        col=1,
    )
    macd_values = pd.concat([
        chart_df["MACD"].fillna(0),
        chart_df["DIF"].fillna(0),
        chart_df["DEA"].fillna(0),
    ])
    macd_low = min(float(macd_values.min()), 0.0)
    macd_high = max(float(macd_values.max()), 0.0)
    macd_pad = max((macd_high - macd_low) * 0.06, 0.01)
    fig.update_yaxes(
        range=[macd_low - macd_pad, macd_high + macd_pad],
        autorange=False,
        fixedrange=True,
        row=3,
        col=1,
    )
    fig.update_yaxes(title_text="价格（元）", row=1, col=1)
    fig.update_yaxes(title_text="万手", row=2, col=1)
    return fig


def _render_autoscale_chart(fig: go.Figure, height: int, min_span_days: int = 7, wheel_zoom: bool = False) -> None:
    """K 线图：X 轴缩放后，按可见区间重算 Y 轴。"""
    payload = fig.to_json().replace("</", "<\\/")
    html = f"""
    <style>
      html, body {{ margin: 0; padding: 0; background: #fff; }}
      #chart {{ width: 100%; height: {height}px; }}
    </style>
    <div id="chart"></div>
    <script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
    <script>
      const fig = {payload};
      const gd = document.getElementById('chart');
      fig.layout.height = {height};
      fig.layout.autosize = true;
      const minSpan = {min_span_days * 86400000};
      let autoTimer = null;
      let wheelTimer = null;
      let wheelZooming = false;
      let lastRangeKey = "";
      const config = {{
        responsive: true,
        scrollZoom: {str(wheel_zoom).lower()},
        displaylogo: false,
        modeBarButtonsToRemove: ['lasso2d', 'select2d']
      }};

      function autoscaleY() {{
        const fullLayout = gd._fullLayout || gd.layout;
        const xr = fullLayout.xaxis && fullLayout.xaxis.range;
        if (!xr || !xr[0] || !xr[1]) return;
        const x0 = new Date(xr[0]).getTime();
        const x1 = new Date(xr[1]).getTime();
        if (!isFinite(x0) || !isFinite(x1)) return;
        const rangeKey = x0 + ":" + x1;
        if (rangeKey === lastRangeKey) return;
        lastRangeKey = rangeKey;

        const full0 = fullLayout.xaxis.minallowed ? new Date(fullLayout.xaxis.minallowed).getTime() : x0;
        const full1 = fullLayout.xaxis.maxallowed ? new Date(fullLayout.xaxis.maxallowed).getTime() : x1;
        if (full1 - full0 > minSpan && x1 - x0 < minSpan) {{
          let center = (x0 + x1) / 2;
          let nx0 = center - minSpan / 2;
          let nx1 = center + minSpan / 2;
          if (nx0 < full0) {{ nx1 += full0 - nx0; nx0 = full0; }}
          if (nx1 > full1) {{ nx0 -= nx1 - full1; nx1 = full1; }}
          Plotly.relayout(gd, {{'xaxis.range': [new Date(nx0).toISOString(), new Date(nx1).toISOString()]}});
          return;
        }}

        function asArray(value) {{
          if (!value) return [];
          return value._inputArray || value;
        }}

        const groups = {{}};
        (gd.data || []).forEach(function(t) {{
          const axis = t.yaxis || 'y';
          if (!groups[axis]) groups[axis] = {{lo: Infinity, hi: -Infinity}};
          const xs = asArray(t.x) || [];
          const lows = t.type === 'candlestick' ? asArray(t.low) : null;
          const highs = t.type === 'candlestick' ? asArray(t.high) : null;
          const ys = t.type === 'candlestick' ? null : asArray(t.y);
          for (let i = 0; i < xs.length; i++) {{
            const time = new Date(xs[i]).getTime();
            if (!(time >= x0 && time <= x1)) continue;
            let values = [];
            if (t.type === 'candlestick') {{
              values = [lows && lows[i], highs && highs[i]];
            }} else if (ys && ys[i] !== null && ys[i] !== undefined) {{
              values = [ys[i]];
            }}
            values.forEach(function(v) {{
              if (v === null || v === undefined || isNaN(v)) return;
              groups[axis].lo = Math.min(groups[axis].lo, v);
              groups[axis].hi = Math.max(groups[axis].hi, v);
            }});
          }}
        }});

        const update = {{}};
        Object.keys(groups).forEach(function(axis) {{
          const g = groups[axis];
          if (!isFinite(g.lo) || !isFinite(g.hi)) return;
          let lo = g.lo;
          let hi = g.hi;
          if (axis === 'y2') {{ lo = 0; hi = hi * 1.1 || 1; }}
          if (axis === 'y3') {{ lo = Math.min(lo, 0); hi = Math.max(hi, 0); }}
          if (hi <= lo) hi = lo + 0.01;
          const step = (hi - lo) / 4;
          const tickvals = [lo, lo + step, lo + step * 2, lo + step * 3, hi];
          const axisKey = axis === 'y' ? 'yaxis' : 'yaxis' + axis.slice(1);
          update[axisKey + '.range'] = [lo, hi];
          update[axisKey + '.tickmode'] = 'array';
          update[axisKey + '.tickvals'] = tickvals;
          update[axisKey + '.ticktext'] = tickvals.map(function(value) {{ return value.toFixed(2); }});
        }});
        if (Object.keys(update).length) Plotly.relayout(gd, update);
      }}

      Plotly.newPlot(gd, fig.data, fig.layout, config).then(function() {{
        autoscaleY();
        gd.addEventListener('wheel', function() {{
          wheelZooming = true;
          if (wheelTimer) clearTimeout(wheelTimer);
          wheelTimer = setTimeout(function() {{
            wheelTimer = null;
            wheelZooming = false;
            autoscaleY();
          }}, 450);
        }}, {{passive: true, capture: true}});
        gd.on('plotly_relayout', function(ev) {{
          if (wheelZooming) return;
          const keys = Object.keys(ev || {{}});
          if (keys.some(function(k) {{
            return k.indexOf('xaxis.range') === 0 || k === 'xaxis.autorange';
          }})) {{
            if (autoTimer) clearTimeout(autoTimer);
            autoTimer = setTimeout(function() {{
              autoTimer = null;
              autoscaleY();
            }}, 250);
          }}
        }});
      }});
    </script>
    """
    components.html(html, height=height + 10, scrolling=False)


def render_chart(
    df: pd.DataFrame, metrics: Dict[str, Any], lookback: int, period: str = "日线"
) -> None:
    fig = build_chart_figure(df, metrics, lookback, period)
    _render_autoscale_chart(
        fig,
        780,
        {"日线": 7, "周线": 28, "月线": 90}.get(period, 7),
        bool(st.session_state.get("kline_wheel_zoom", False)),
    )
    st.caption("默认用鼠标框选区间缩放；勾选侧边栏「K线滚轮缩放」可启用滚轮。")


def _intraday_stats(
    df: pd.DataFrame, metrics: Dict[str, Any], flow: Optional[Dict[str, Any]], days: int
) -> Dict[str, Any]:
    prices = df["价格"].astype(float)
    volumes = df["成交量"].fillna(0).astype(float)
    high = float(prices.max())
    low = float(prices.min())
    last = float(prices.iloc[-1])
    total = float(volumes.sum())
    vwap = float((prices * volumes).sum() / total) if total > 0 else last
    fmt = "%H:%M" if days <= 1 else "%m-%d %H:%M"
    high_time = df.loc[prices.idxmax(), "时间"].strftime(fmt)
    low_time = df.loc[prices.idxmin(), "时间"].strftime(fmt)
    pos = (last - low) / (high - low) * 100 if high > low else 50.0
    return {
        "last": last,
        "high": high,
        "low": low,
        "vwap": vwap,
        "high_time": high_time,
        "low_time": low_time,
        "pos": pos,
        "vol_ratio": _safe_float(metrics.get("volume_ratio")),
        "change_pct": _safe_float(metrics.get("change_pct")),
        "large_total": _safe_float(flow.get("large_total")) if flow else None,
        "main": _safe_float(flow.get("main")) if flow else None,
    }


def evaluate_intraday_signal(stats: Dict[str, Any]) -> Dict[str, Any]:
    score = 0
    reasons: List[str] = []
    price = stats.get("last")
    vwap = stats.get("vwap")
    if price is not None and vwap:
        if price > vwap:
            score += 1
            reasons.append("价在分时均价上方（+1）")
        elif price < vwap:
            score -= 1
            reasons.append("价在分时均价下方（-1）")
    large = stats.get("large_total")
    if large is not None and abs(large) >= 1e7:
        if large > 0:
            score += 1
            reasons.append("大单净流入 " + _fmt_amount(large) + "（+1）")
        else:
            score -= 1
            reasons.append("大单净流出 " + _fmt_amount(abs(large)) + "（-1）")
    vr = stats.get("vol_ratio")
    chg = stats.get("change_pct")
    if vr is not None and vr >= 1.5 and chg is not None:
        if chg > 0:
            score += 1
            reasons.append("放量上涨（+1）")
        elif chg < 0:
            score -= 1
            reasons.append("放量下跌（-1）")
    pos = stats.get("pos")
    if pos is not None:
        if pos >= 85:
            score -= 1
            reasons.append("接近分时高点（-1）")
        elif pos <= 15:
            score += 1
            reasons.append("接近分时低点（+1）")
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


def render_intraday_quote_strip(metrics: Dict[str, Any]) -> None:
    high = _fmt_price(metrics.get("high"))
    low = _fmt_price(metrics.get("low"))
    open_price = _fmt_price(metrics.get("open"))
    pe = _fmt_price(metrics.get("pe"), 2)
    volume_ratio = _safe_float(metrics.get("volume_ratio"))
    items = [
        ("高", high, "up"),
        ("低", low, "down"),
        ("开", open_price, "flat"),
        ("市值", str(metrics.get("market_cap") or "—"), "flat"),
        ("流通", str(metrics.get("float_market_cap") or "—"), "flat"),
        ("市盈TTM", pe, "flat"),
        ("量比", _fmt_price(volume_ratio, 2), "up" if (volume_ratio or 0) >= 1.5 else "flat"),
        ("换手", _fmt_pct(metrics.get("turnover"), signed=False), "flat"),
        ("额", _fmt_amount(metrics.get("amount")), "flat"),
    ]
    cells = "".join(
        f'<div class="item"><span class="k">{label}</span>'
        f'<span class="v {tone}">{value}</span></div>'
        for label, value, tone in items
    )
    st.markdown(f'<div class="quote-strip">{cells}</div>', unsafe_allow_html=True)


def render_intraday_panel(
    stats: Dict[str, Any], flow: Optional[Dict[str, Any]], days: int
) -> None:
    vr = stats.get("vol_ratio")
    large = stats.get("large_total")
    vwap = stats.get("vwap")
    diff = (stats["last"] / vwap - 1) * 100 if vwap else None
    cards = [
        _metric_card(
            "量比",
            _fmt_price(vr, 2),
            "≥1.5 放量" if (vr or 0) >= 1.5 else "≤1.5 平量",
            "up" if (vr or 0) >= 1.5 else "flat",
        ),
        _metric_card(
            "大单净量",
            _fmt_amount(large),
            ("主力 " + _fmt_amount(flow.get("main"))) if flow else "资金流不可用",
            _tone(large),
        ),
        _metric_card(
            "分时均价",
            _fmt_price(vwap),
            "偏离 " + _fmt_pct(diff),
            _tone(diff),
        ),
        _metric_card(
            "分时顶底" if days <= 1 else "5日顶底",
            f"{_fmt_price(stats['low'])} ~ {_fmt_price(stats['high'])}",
            f"位置 {stats['pos']:.0f}% · 高 {stats['high_time']} · 低 {stats['low_time']}",
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)

    sig = evaluate_intraday_signal(stats)
    color = {
        "买点信号": "#e5484d",
        "偏多观察": "#e5484d",
        "卖点信号": "#16a34a",
        "偏空观察": "#16a34a",
    }.get(sig["signal"], "#9aa0a6")
    st.markdown(
        f"**🧭 分时买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
        f"{html.escape(sig['signal'])}</span>"
        f"　<span style='opacity:.7'>评分 {sig['score']:+d}</span>",
        unsafe_allow_html=True,
    )
    if sig["reasons"]:
        st.caption("；".join(sig["reasons"]))
    st.caption("⚠️ 分时信号由均价、量比、大单净量、分时位置规则判断，仅供参考。")


def _td9_markers(prices: np.ndarray) -> Tuple[List[int], List[int]]:
    """简化版九转序列：连续 9 根低于/高于 4 根前收盘。"""
    buy: List[int] = []
    sell: List[int] = []
    count = 0
    for i in range(4, len(prices)):
        if prices[i] < prices[i - 4]:
            count = count + 1 if count > 0 else 1
        elif prices[i] > prices[i - 4]:
            count = count - 1 if count < 0 else -1
        else:
            count = 0
        if count >= 9 and count % 9 == 0:
            buy.append(i)
        elif count <= -9 and count % 9 == 0:
            sell.append(i)
    return buy, sell


def build_intraday_figure(
    df: pd.DataFrame,
    prev_close: Optional[float],
    title: str,
    days: int,
    height: int = 780,
    flow: Optional[Dict[str, Any]] = None,
    sub_indicator: str = "成交量",
    pct_base: Optional[float] = None,
    volume_ratio: Optional[float] = None,
) -> go.Figure:
    sub_title = {
        "大单净量": "大单净量（元）",
        "资金博弈": "资金博弈（元）",
        "分时顶底": "分时顶底（位置%）",
    }.get(sub_indicator, "成交量（手）")
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.06,
        row_heights=[0.72, 0.28],
        subplot_titles=(title, sub_title),
        specs=[[{"secondary_y": True}], [{}]],
    )
    if not df.empty:
        minutes = df["时间"].dt.hour * 60 + df["时间"].dt.minute
        in_session = ((minutes >= 9 * 60 + 30) & (minutes <= 11 * 60 + 30)) | (
            (minutes >= 13 * 60) & (minutes <= 15 * 60)
        )
        df = df.loc[in_session].reset_index(drop=True)
    times = df["时间"]
    price_series = df["价格"].astype(float)
    time_text = times.dt.strftime("%H:%M" if days <= 1 else "%m-%d %H:%M")

    if days <= 1:
        def _display(ts: pd.Timestamp) -> float:
            mins = ts.hour * 60 + ts.minute
            if mins <= 11 * 60 + 30:
                value = float(mins - (9 * 60 + 30))
            else:
                value = float(120 + (mins - 13 * 60))
            return max(0.0, min(240.0, value))

        x_vals = [_display(ts) for ts in times]
        tickvals = [0, 30, 60, 90, 120, 150, 180, 210, 240]
        ticktext = [
            "09:30", "10:00", "10:30", "11:00", "11:30",
            "13:30", "14:00", "14:30", "15:00",
        ]
        min_allowed, max_allowed = 0.0, 240.0
    else:
        dates = list(dict.fromkeys(times.dt.normalize()))
        day_index = {day: i for i, day in enumerate(dates)}
        x_vals = []
        for ts in times:
            mins = ts.hour * 60 + ts.minute
            intraday = float(mins - (9 * 60 + 30)) if mins <= 11 * 60 + 30 else float(120 + (mins - 13 * 60))
            intraday = max(0.0, min(240.0, intraday))
            x_vals.append(day_index[ts.normalize()] * 240 + intraday)
        tickvals, ticktext = [], []
        for i, day in enumerate(dates):
            tickvals.append(i * 240)
            ticktext.append(f"{day:%m-%d}")
        min_allowed, max_allowed = 0.0, float((len(dates) - 1) * 240 + 240)

    price_values = df["价格"].astype(float).to_numpy()
    volumes = df["成交量"].fillna(0).astype(float).to_numpy()
    pct_values = (
        (price_values / pct_base - 1) * 100
        if pct_base and pct_base > 0
        else np.zeros(len(price_values))
    )
    time_labels = list(time_text)
    if days <= 1:
        group_positions = [list(range(len(df)))]
    else:
        day_values = list(dict.fromkeys(times.dt.normalize().tolist()))
        day_series = times.dt.normalize()
        group_positions = [
            [i for i, value in enumerate(day_series) if value == day]
            for day in day_values
        ]

    last_price = float(df["价格"].iloc[-1])
    color = UP_COLOR if (prev_close is None or last_price >= prev_close) else DOWN_COLOR
    vwap_values = np.full(len(df), np.nan, dtype=float)
    for positions in group_positions:
        prices_part = price_values[positions]
        volumes_part = volumes[positions]
        cum_vol = np.cumsum(volumes_part)
        cum_vol[cum_vol == 0] = np.nan
        vwap_values[positions] = np.cumsum(prices_part * volumes_part) / cum_vol
        fig.add_trace(
            go.Scatter(
                x=[x_vals[i] for i in positions],
                y=prices_part,
                mode="lines",
                name="价格",
                line=dict(color=color, width=1.6),
                showlegend=False,
                customdata=[
                    [time_labels[i], float(price_values[i]), float(pct_values[i])]
                    for i in positions
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>价格 %{customdata[1]:.2f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=[x_vals[i] for i in positions],
                y=vwap_values[positions],
                mode="lines",
                name="分时均价",
                line=dict(color="#f59e0b", width=1.2),
                showlegend=False,
                customdata=[
                    [
                        time_labels[i],
                        float(vwap_values[i]),
                        float((vwap_values[i] / pct_base - 1) * 100)
                        if pct_base and pct_base > 0 and not np.isnan(vwap_values[i])
                        else 0.0,
                    ]
                    for i in positions
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>均价 %{customdata[1]:.2f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )
    hi_pos = int(np.argmax(price_values))
    lo_pos = int(np.argmin(price_values))
    price_span = max(float(price_values.max() - price_values.min()), 0.01)
    label_offset = price_span * 0.075
    nine_offset = price_span * 0.075
    text_gap = price_span * 0.03

    def _offset_label(
        x_value: float,
        base_y: float,
        text: str,
        color_value: str,
        direction: str,
        offset: float,
        size: int = 11,
    ) -> None:
        target_y = base_y + offset if direction == "up" else base_y - offset
        text_y = target_y + text_gap if direction == "up" else target_y - text_gap
        text_x = x_value
        ratio = (x_value - min_allowed) / max(max_allowed - min_allowed, 1.0)
        if ratio <= 0.08:
            text_position = "middle right"
        elif ratio >= 0.92:
            text_position = "middle left"
        else:
            text_position = "middle center"
        fig.add_trace(
            go.Scatter(
                x=[x_value, text_x],
                y=[base_y, target_y],
                mode="lines",
                line=dict(color=color_value, width=1, dash="dash"),
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=[text_x],
                y=[text_y],
                mode="text",
                text=[text],
                textposition=text_position,
                textfont=dict(color=color_value, size=size),
                cliponaxis=False,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )

    high_direction = "up"
    _offset_label(
        x_vals[hi_pos],
        price_values[hi_pos],
        f"高 {price_values[hi_pos]:.2f}",
        UP_COLOR,
        high_direction,
        label_offset,
    )
    low_direction = "down"
    _offset_label(
        x_vals[lo_pos],
        price_values[lo_pos],
        f"低 {price_values[lo_pos]:.2f}",
        DOWN_COLOR,
        low_direction,
        label_offset,
    )

    buy_marks, sell_marks = _td9_markers(price_values)
    for marks, mark_color, direction in (
        (buy_marks, DOWN_COLOR, "down"),
        (sell_marks, UP_COLOR, "up"),
    ):
        if not marks:
            continue
        line_x: List[Optional[float]] = []
        line_y: List[Optional[float]] = []
        text_x: List[float] = []
        text_y: List[float] = []
        for i in marks:
            base_y = float(price_values[i])
            target_y = base_y - nine_offset if direction == "down" else base_y + nine_offset
            line_x.extend([x_vals[i], x_vals[i], None])
            line_y.extend([base_y, target_y, None])
            text_x.append(x_vals[i])
            text_y.append(target_y + text_gap if direction == "up" else target_y - text_gap)
        fig.add_trace(
            go.Scatter(
                x=line_x,
                y=line_y,
                mode="lines",
                line=dict(color=mark_color, width=0.8, dash="dash"),
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=text_x,
                y=text_y,
                mode="text",
                text=["9"] * len(text_x),
                textposition="middle center",
                textfont=dict(color=mark_color, size=10),
                cliponaxis=False,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )

    zero_line = pct_base if pct_base else prev_close
    if zero_line:
        fig.add_hline(
            y=zero_line,
            line_dash="dot",
            line_color="rgba(128,128,128,0.7)",
            row=1,
            col=1,
        )
    used_flow = False
    if sub_indicator == "MACDFS":
        macd_df = pd.DataFrame({"价格": price_values})
        dif_values = np.full(len(df), np.nan, dtype=float)
        dea_values = np.full(len(df), np.nan, dtype=float)
        hist_values = np.full(len(df), np.nan, dtype=float)
        for positions in group_positions:
            prices_part = pd.Series(price_values[positions])
            ema12 = prices_part.ewm(span=12, adjust=False).mean()
            ema26 = prices_part.ewm(span=26, adjust=False).mean()
            dif_part = ema12 - ema26
            dea_part = dif_part.ewm(span=9, adjust=False).mean()
            hist_part = (dif_part - dea_part) * 2
            dif_values[positions] = dif_part.to_numpy()
            dea_values[positions] = dea_part.to_numpy()
            hist_values[positions] = hist_part.to_numpy()
        hist_colors = [UP_COLOR if value >= 0 else DOWN_COLOR for value in hist_values]
        fig.add_trace(
            go.Bar(
                x=x_vals, y=hist_values, name="MACDFS 柱",
                marker_color=hist_colors, opacity=0.55,
                hovertemplate="MACDFS %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=dif_values, mode="lines", name="DIF",
                line=dict(color="#3b82f6", width=1.2),
                hovertemplate="DIF %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=dea_values, mode="lines", name="DEA",
                line=dict(color="#f59e0b", width=1.2),
                hovertemplate="DEA %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1)
        used_flow = True
    elif sub_indicator == "量比":
        ratio_value = _safe_float(volume_ratio)
        if ratio_value is not None:
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=[ratio_value] * len(x_vals),
                    mode="lines",
                    name="量比",
                    line=dict(color="#8b5cf6", width=1.4),
                    hovertemplate="量比 %{y:.2f}<extra></extra>",
                ),
                row=2, col=1,
            )
            fig.add_hline(
                y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
            )
        used_flow = True
    elif sub_indicator == "成交对比":
        avg_volume = float(volumes[volumes > 0].mean()) if (volumes > 0).any() else 0.0
        if avg_volume > 0:
            ratio_series = volumes / avg_volume
            ratio_colors = [UP_COLOR if value >= 1 else DOWN_COLOR for value in ratio_series]
            fig.add_trace(
                go.Bar(
                    x=x_vals,
                    y=ratio_series,
                    name="成交对比",
                    marker_color=ratio_colors,
                    opacity=0.6,
                    hovertemplate="成交对比 %{y:.2f}倍<extra></extra>",
                ),
                row=2, col=1,
            )
            fig.add_hline(
                y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
            )
        used_flow = True
    elif sub_indicator in ("大单净量", "资金博弈", "大单金额") and days <= 1 and flow and "series" in flow:
        flow_df = flow["series"]
        flow_x = [_display(ts) for ts in flow_df["时间"]]
        if sub_indicator == "大单金额":
            large_amount = (
                flow_df["大单"].fillna(0).astype(float)
                + flow_df["超大单"].fillna(0).astype(float)
            ) / 1e8
            fig.add_trace(
                go.Scatter(
                    x=flow_x, y=large_amount, mode="lines", name="大单金额",
                    line=dict(color="#e5484d", width=1.4),
                    hovertemplate="大单金额 %{y:.2f}亿<extra></extra>",
                ),
                row=2, col=1,
            )
        elif sub_indicator == "大单净量":
            large_net = flow_df["大单"].fillna(0).astype(float) + flow_df["超大单"].fillna(0).astype(float)
            fig.add_trace(
                go.Scatter(
                    x=flow_x, y=large_net, mode="lines", name="大单净量",
                    line=dict(color="#e5484d", width=1.4),
                    hovertemplate="大单净量 %{y:,.0f}<extra></extra>",
                ),
                row=2, col=1,
            )
        else:
            for col_name, color in [
                ("超大单", "#e5484d"), ("大单", "#f59e0b"),
                ("中单", "#3b82f6"), ("小单", "#16a34a"),
            ]:
                fig.add_trace(
                    go.Scatter(
                        x=flow_x, y=flow_df[col_name].fillna(0).astype(float),
                        mode="lines", name=col_name,
                        line=dict(color=color, width=1.1),
                        hovertemplate=f"{col_name} %{{y:,.0f}}<extra></extra>",
                    ),
                    row=2, col=1,
                )
        fig.add_hline(
            y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
        )
        used_flow = True
    if not used_flow and sub_indicator == "分时顶底":
        running_high = price_series.cummax()
        running_low = price_series.cummin()
        pos = (price_series - running_low) / (running_high - running_low).replace(0, np.nan) * 100
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=pos, mode="lines", name="分时位置",
                line=dict(color="#8b5cf6", width=1.2),
                hovertemplate="位置 %{y:.1f}%<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_hline(y=80, line_dash="dot", line_color="rgba(229,72,77,0.5)", row=2, col=1)
        fig.add_hline(y=20, line_dash="dot", line_color="rgba(22,163,74,0.5)", row=2, col=1)
        fig.update_yaxes(range=[0, 100], row=2, col=1)
    elif not used_flow:
        price_list = price_series.tolist()
        vol_colors = []
        for i, price_value in enumerate(price_list):
            if i == 0:
                reference = prev_close if prev_close else price_value
            else:
                reference = price_list[i - 1]
            vol_colors.append(UP_COLOR if price_value >= reference else DOWN_COLOR)
        fig.add_trace(
            go.Bar(
                x=x_vals,
                y=df["成交量"],
                name="成交量",
                marker_color=vol_colors,
                opacity=0.6,
                showlegend=False,
                customdata=[
                    [time_labels[i], float(volumes[i]), float(pct_values[i])]
                    for i in range(len(time_labels))
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>成交量 %{customdata[1]:,.0f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=2, col=1,
        )
    fig.update_layout(
        template="plotly_white",
        height=height,
        hovermode="closest",
        hoverdistance=25,
        margin=dict(l=65, r=20, t=70, b=40),
        showlegend=True,
        legend=dict(orientation="h", y=1.12, x=1, xanchor="right", font=dict(size=10)),
        plot_bgcolor="white",
        paper_bgcolor="white",
    )
    fig.update_xaxes(
        type="linear",
        range=[min_allowed, max_allowed],
        minallowed=min_allowed,
        maxallowed=max_allowed,
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickmode="array",
        tickvals=tickvals,
        ticktext=ticktext,
        tickangle=0 if days <= 1 else -30,
    )
    price_series = pd.Series(price_values)
    vwap_series = pd.Series(vwap_values).dropna()
    display_pct: Optional[float] = None
    if pct_base and pct_base > 0:
        max_abs_pct = float(np.nanmax(np.abs(price_values / pct_base - 1)) * 100)
        if not vwap_series.empty:
            max_abs_pct = max(
                max_abs_pct,
                float(np.nanmax(np.abs(vwap_series / pct_base - 1)) * 100),
            )
        max_abs_pct = max(max_abs_pct, 0.01)
        display_pct = max_abs_pct
        axis_pct = max(display_pct * 1.25, display_pct + 0.8)
        fig.update_yaxes(
            range=[
                pct_base * (1 - axis_pct / 100),
                pct_base * (1 + axis_pct / 100),
            ],
            row=1,
            col=1,
        )
    elif not price_series.empty and not vwap_series.empty:
        y_low = float(min(price_series.min(), vwap_series.min()))
        y_high = float(max(price_series.max(), vwap_series.max()))
        pad = max((y_high - y_low) * 0.10, 0.01)
        fig.update_yaxes(range=[y_low - pad, y_high + pad], row=1, col=1)
    fig.update_yaxes(
        showgrid=True, gridcolor="rgba(128,128,128,0.12)", fixedrange=True, row=1, col=1
    )
    fig.update_yaxes(
        showgrid=True, gridcolor="rgba(128,128,128,0.12)", fixedrange=True, row=2, col=1
    )
    fig.update_yaxes(title_text="价格（元）", row=1, col=1)
    if sub_indicator == "MACDFS":
        fig.update_yaxes(title_text="MACDFS", row=2, col=1)
    elif sub_indicator == "量比":
        fig.update_yaxes(title_text="量比", row=2, col=1)
    elif sub_indicator == "成交对比":
        fig.update_yaxes(title_text="倍数", row=2, col=1)
    elif sub_indicator == "大单金额":
        fig.update_yaxes(title_text="亿元", row=2, col=1)
    elif sub_indicator in ("大单净量", "资金博弈") and used_flow:
        fig.update_yaxes(title_text="元", row=2, col=1)
    elif sub_indicator == "分时顶底":
        fig.update_yaxes(title_text="位置%", row=2, col=1)
    else:
        fig.update_yaxes(title_text="手", row=2, col=1)

    if pct_base and display_pct:
        fig.add_trace(
            go.Scatter(
                x=[x_vals[0], x_vals[-1]],
                y=[-axis_pct, axis_pct],
                mode="lines",
                opacity=0,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
            secondary_y=True,
        )
        mid_pct = display_pct / 2
        left_ticks = [
            pct_base * (1 - display_pct / 100),
            pct_base * (1 - mid_pct / 100),
            pct_base,
            pct_base * (1 + mid_pct / 100),
            pct_base * (1 + display_pct / 100),
        ]
        fig.update_yaxes(
            tickmode="array",
            tickvals=left_ticks,
            ticktext=[f"{value:.2f}" for value in left_ticks],
            range=[
                pct_base * (1 - axis_pct / 100),
                pct_base * (1 + axis_pct / 100),
            ],
            row=1,
            col=1,
        )
        fig.update_yaxes(
            title_text="涨跌幅",
            tickmode="array",
            tickvals=[-display_pct, -mid_pct, 0, mid_pct, display_pct],
            ticktext=[
                f"-{display_pct:.1f}%",
                f"-{mid_pct:.1f}%",
                "0%",
                f"+{mid_pct:.1f}%",
                f"+{display_pct:.1f}%",
            ],
            range=[-axis_pct, axis_pct],
            showgrid=False,
            showline=True,
            linewidth=1,
            linecolor="rgba(128,128,128,0.6)",
            tickfont=dict(size=9),
            fixedrange=True,
            zeroline=False,
            automargin=True,
            secondary_y=True,
            row=1,
            col=1,
        )
        fig.update_layout(margin=dict(l=65, r=90, t=70, b=40))
    return fig


def _lookback_for_period(period: str, base: int) -> int:
    """周线/月线需要更长的历史数据。"""
    if period == "周线":
        return max(base, 250)
    if period == "月线":
        return max(base, 750)
    return base


def _render_bulk_controls() -> None:
    if "bulk_view" not in st.session_state:
        st.session_state["bulk_view"] = ""
    if st.button("📊 一键查看持仓", width="stretch", key="bulk_holdings_btn"):
        st.session_state["bulk_view"] = "holdings"
        st.rerun()
    if st.button("⭐ 一键查看自选", width="stretch", key="bulk_watchlist_btn"):
        st.session_state["bulk_view"] = "watchlist"
        st.rerun()


def render_bulk_charts(period: str = "1日", lookback: int = LOOKBACK_DEFAULT, adjust: str = "qfq") -> None:
    mode = st.session_state.get("bulk_view", "")
    if mode not in ("holdings", "watchlist"):
        return
    df, _ = load_portfolio()
    if df.empty:
        st.info("暂无持仓或自选。")
        return
    if mode == "holdings":
        subset = df[~df["自选"].fillna(False)] if "自选" in df.columns else df
        title = "全部持仓"
    else:
        subset = df[df["自选"].fillna(False)] if "自选" in df.columns else df.iloc[0:0]
        title = "全部自选"
    if subset.empty:
        st.info(f"暂无{title}数据。")
        return

    if mode == "holdings":
        today_log = load_trade_log()
        if not today_log.empty:
            today_log = today_log[
                today_log["日期"].dt.normalize() == pd.Timestamp.now().normalize()
            ]
        if not today_log.empty:
            ops = "、".join(
                f"{row['名称']} {row['方向']}@{float(row['价格']):.3f}"
                for _, row in today_log.iterrows()
            )
            total_pnl = float(today_log["实现盈亏"].fillna(0).sum())
            st.caption(f"今日操作：{ops}；合计实现盈亏 {total_pnl:+,.2f}")

    stat_rows: List[Dict[str, Any]] = []
    for _, row in subset.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        quote = _fetch_quote(code)
        data = quote.get("data", {}) if quote.get("ok") else {}

        def _yi(key: str) -> Optional[float]:
            value = _safe_float(data.get(key))
            return round(value / 1e8, 2) if value is not None else None

        stat_rows.append({
            "名称": str(row.get("名称") or code),
            "代码": code,
            "最新": _safe_float(data.get("最新")),
            "涨跌%": _safe_float(data.get("涨幅")),
            "高": _safe_float(data.get("最高")),
            "低": _safe_float(data.get("最低")),
            "开": _safe_float(data.get("今开")),
            "市值(亿)": _yi("总市值"),
            "流通(亿)": _yi("流通市值"),
            "市盈": _safe_float(data.get("市盈率")),
            "量比": _safe_float(data.get("量比")),
            "换手%": _safe_float(data.get("换手")),
            "额(亿)": _yi("金额"),
        })
    if stat_rows:
        st.markdown(f"**{title} · 盘口数据**")
        st.dataframe(
            pd.DataFrame(stat_rows),
            width="stretch",
            height=40 + 35 * len(stat_rows),
            row_height=35,
            hide_index=True,
            column_config={
                "名称": st.column_config.TextColumn("名称", width="medium"),
                "代码": st.column_config.TextColumn("代码", width="small"),
                "最新": st.column_config.NumberColumn("最新", format="%.2f", width="small"),
                "涨跌%": st.column_config.NumberColumn("涨跌%", format="%.2f", width="small"),
                "高": st.column_config.NumberColumn("高", format="%.2f", width="small"),
                "低": st.column_config.NumberColumn("低", format="%.2f", width="small"),
                "开": st.column_config.NumberColumn("开", format="%.2f", width="small"),
                "市值(亿)": st.column_config.NumberColumn("市值(亿)", format="%.2f", width="small"),
                "流通(亿)": st.column_config.NumberColumn("流通(亿)", format="%.2f", width="small"),
                "市盈": st.column_config.NumberColumn("市盈", format="%.2f", width="small"),
                "量比": st.column_config.NumberColumn("量比", format="%.2f", width="small"),
                "换手%": st.column_config.NumberColumn("换手%", format="%.2f", width="small"),
                "额(亿)": st.column_config.NumberColumn("额(亿)", format="%.2f", width="small"),
            },
        )

    st.markdown(f"**{title} · {period}**")
    for _, row in subset.iterrows():
        code = _clean_stock_code(row.get("代码"))
        name = str(row.get("名称") or code)
        if not code:
            continue
        if period in ("1日", "5日"):
            days = 1 if period == "1日" else 5
            intra = _fetch_intraday_cached(code, days)
            if intra.empty:
                st.warning(f"{name}（{code}）分时不可用")
                continue
            quote = _fetch_quote(code)
            quote_data = quote.get("data", {}) if quote.get("ok") else {}
            prev_close = _safe_float(quote_data.get("昨收"))
            last = float(intra["价格"].iloc[-1])
            chg = (last / prev_close - 1) * 100 if prev_close else None
            if days == 1:
                pct_base = _positive_float(quote_data.get("昨收")) or float(
                    intra["价格"].iloc[0]
                )
            else:
                first_day = intra["时间"].iloc[0].normalize().date()
                pct_base = _prev_close_before(code, first_day, adjust) or float(
                    intra["价格"].iloc[0]
                )
            st.markdown(
                f"<div style='text-align:center;font-size:0.85rem;opacity:0.75;"
                f"margin:0.2rem 0 0.35rem 0;'>{html.escape(name)}（{code}）　"
                f"{_fmt_price(last)}　{_fmt_pct(chg)}</div>",
                unsafe_allow_html=True,
            )
            fig = build_intraday_figure(
                intra, prev_close, "", days, height=480, pct_base=pct_base
            )
            fig.update_xaxes(fixedrange=True)
            st.plotly_chart(
                fig,
                width="stretch",
                config={"displaylogo": False, "scrollZoom": False},
                key=f"bulk_{code}",
            )
        else:
            try:
                metrics_i, daily_i, _ = load_market_data(
                    code, _lookback_for_period(period, lookback), adjust
                )
            except Exception as exc:  # noqa: BLE001
                st.warning(f"{name}（{code}）K线不可用：{_human_error(exc)}")
                continue
            chart_i = daily_i
            if period in ("周线", "月线"):
                chart_i = calculate_indicators(_resample_history(daily_i, period))
            bulk_lookback = lookback
            if period == "周线":
                bulk_lookback = max(40, lookback // 3)
            elif period == "月线":
                bulk_lookback = max(24, lookback // 6)
            st.markdown(
                f"<div style='text-align:center;font-size:0.85rem;opacity:0.75;"
                f"margin:0.2rem 0 0.35rem 0;'>{html.escape(name)}（{code}）　"
                f"{_fmt_price(metrics_i.get('price'))}　"
                f"{_fmt_pct(metrics_i.get('change_pct'))}</div>",
                unsafe_allow_html=True,
            )
            fig = build_chart_figure(
                chart_i, metrics_i, bulk_lookback, period, height=620
            )
            if st.session_state.get("bulk_k_autoscale"):
                _render_autoscale_chart(
                    fig,
                    620,
                    {"日线": 7, "周线": 28, "月线": 90}.get(period, 7),
                    bool(st.session_state.get("kline_wheel_zoom", False)),
                )
            else:
                st.plotly_chart(
                    fig,
                    width="stretch",
                    config={
                        "displaylogo": False,
                        "scrollZoom": bool(st.session_state.get("kline_wheel_zoom", False)),
                    },
                    key=f"bulk_k_{code}",
                )


def render_period_chart(
    symbol: str,
    metrics: Dict[str, Any],
    daily_df: pd.DataFrame,
    period: str,
    lookback: int,
) -> None:
    """根据周期渲染：1日/5日分时，日线/周线/月线 K 线。"""
    if period in ("1日", "5日"):
        days = 1 if period == "1日" else 5
        intra = _fetch_intraday_cached(symbol, days)
        if intra.empty:
            st.session_state["_chart_period_fallback"] = "日线"
            st.session_state["_chart_period_notice"] = "分时数据暂不可用，已自动切换到日线。"
            st.rerun()
        else:
            flow = _fetch_intraday_fund_flow(symbol)
            sub_indicator = "成交量"
            options = ["成交量", "MACDFS", "量比", "成交对比", "分时顶底"]
            if days == 1 and flow:
                options += ["资金博弈", "大单净量", "大单金额"]
            sub_indicator = st.selectbox(
                "分时副图",
                options,
                index=0,
                key=f"intraday_subindicator_{days}",
            )
            stats = _intraday_stats(intra, metrics, flow, days)
            render_intraday_quote_strip(metrics)
            render_intraday_panel(stats, flow, days)
            pct_base: Optional[float]
            if days == 1:
                pct_base = _positive_float(metrics.get("prev_close")) or float(
                    intra["价格"].iloc[0]
                )
            else:
                first_day = intra["时间"].iloc[0].normalize().date()
                previous_days = daily_df[daily_df["日期"].dt.date < first_day]
                pct_base = (
                    _positive_float(previous_days.iloc[-1]["收盘"])
                    if not previous_days.empty
                    else None
                ) or _positive_float(metrics.get("prev_close")) or float(
                    intra["价格"].iloc[0]
                )
            chart_intra = intra
            chart_days = days
            fig = build_intraday_figure(
                chart_intra,
                metrics.get("prev_close"),
                f"{metrics.get('name', symbol)}（{symbol}）{period}分时",
                chart_days,
                flow=flow,
                sub_indicator=sub_indicator,
                pct_base=pct_base,
                volume_ratio=_safe_float(metrics.get("volume_ratio")),
            )
            fig.update_xaxes(fixedrange=True)
            st.plotly_chart(
                fig, width="stretch",
                config={"displaylogo": False, "scrollZoom": False},
            )
            base_note = "昨日收盘" if days == 1 else "5日窗口前收"
            st.caption(
                f"橙线为分时均价，灰虚线为昨收；右轴 0% = {base_note}。"
            )
            return
    chart_df = _resample_history(daily_df, period)
    chart_df = calculate_indicators(chart_df)
    if period == "周线":
        lookback = max(40, lookback // 3)
    elif period == "月线":
        lookback = max(24, lookback // 6)
    render_chart(chart_df, metrics, lookback, period)


# ---------------------------------------------------------------------------
# 分析层：组装上下文 -> 大模型 / 本地规则
# ---------------------------------------------------------------------------
def _compact_recent(df: pd.DataFrame, n: int = 20) -> str:
    rows = []
    for _, r in df.tail(n).iterrows():
        rows.append(
            f"{r['日期'].strftime('%m-%d')} 开{_fmt_price(r['开盘'])} 高{_fmt_price(r['最高'])} "
            f"低{_fmt_price(r['最低'])} 收{_fmt_price(r['收盘'])} "
            f"涨{_fmt_pct(r['涨跌幅'])} 量{_fmt_volume(r['成交量'])} 换{_fmt_pct(r['换手率'], signed=False)}"
        )
    return "\n".join(rows)


def build_context(metrics: Dict[str, Any], df: pd.DataFrame) -> str:
    m = metrics
    cross = m["macd_cross"]
    macd_state = "—"
    if cross:
        macd_state = f"{'金叉' if cross['type'] == 'golden' else '死叉'}（{cross['date']}，{cross['bars_ago']}个交易日前）"
    ma_state = "—"
    if m["ma_cross"]:
        ma_state = f"{'金叉' if m['ma_cross']['type'] == 'golden' else '死叉'}（{m['ma_cross']['date']}，{m['ma_cross']['bars_ago']}个交易日前）"

    margin = m.get("margin")
    if margin:
        margin_text = (
            f"{margin.get('date', '')} 融资买入额 {_fmt_amount(margin.get('buy'))}，"
            f"融资余额 {_fmt_amount(margin.get('balance'))}，"
            f"融券余额 {_fmt_amount(margin.get('short_balance'))}，"
            f"融资融券余额 {_fmt_amount(margin.get('total'))}"
        )
    else:
        margin_text = "暂无"

    return f"""
【标的】{m['name']}（{m['symbol']}）｜行业：{m['industry']}
【行情】最新价 ¥{_fmt_price(m['price'])}，涨跌幅 {_fmt_pct(m['change_pct'])}，昨收 ¥{_fmt_price(m['prev_close'])}
【量能】成交量 {_fmt_volume(m['volume_hand'])}，成交额 {_fmt_amount(m['amount'])}，换手率 {_fmt_pct(m['turnover'], signed=False)}，量比 {_fmt_price(m['volume_ratio'], 2)}，5日量比 {_fmt_price(m['volume_ratio_5'], 2)}
【均线】MA5 {_fmt_price(m['ma5'])}，MA20 {_fmt_price(m['ma20'])}，现价偏离 MA20 {_fmt_pct(m['price_vs_ma20'])}；最近 MA5/MA20 交叉：{ma_state}
【MACD】DIF {_fmt_price(m['dif'], 3)}，DEA {_fmt_price(m['dea'], 3)}，柱值 {_fmt_price(m['macd'], 3)}；最近交叉：{macd_state}
【其它】RSI14 {_fmt_price(m['rsi14'], 1)}，ATR14 {_fmt_price(m['atr_pct'], 1)}%，5日涨跌 {_fmt_pct(m['ret5'])}，20日涨跌 {_fmt_pct(m['ret20'])}
【价位】20日高 {_fmt_price(m['high20'])} / 低 {_fmt_price(m['low20'])}，20日区间位置 {_fmt_price(m['pos20'], 1)}%；60日高 {_fmt_price(m['high60'])} / 低 {_fmt_price(m['low60'])}
【市值】总市值 {m['market_cap']}，流通市值 {m['float_market_cap']}
【融资融券】{margin_text}
【今日操作（仅价格，不含数量）】
{ops_text}
【数据】行情日期 {m['data_date']}，抓取时间 {m['quote_time']}，来源 {m['data_source']}
【近20个交易日日线】(月-日 开/高/低/收/涨跌幅/成交量/换手率)
{_compact_recent(df, 20)}
""".strip()


SYSTEM_PROMPT = (
    "你是一名严谨、客观的 A 股技术面研究员。"
    "只依据用户提供的行情、技术指标与融资融券数据分析；"
    "不得编造公告或基本面细节，也不得编造未提供的资金流向。"
    "不要给出确定性收益承诺，也不要发布具体买卖指令；用“观察 / 若…则…”的表述，"
    "并始终提醒“技术分析不构成投资建议”。输出为中文 Markdown。"
)


def build_analysis_prompt(context: str) -> str:
    return (
        "请基于以下数据，输出一份多维度技术面诊断报告，结构如下：\n\n"
        "## 一、盘面速览\n"
        "## 二、趋势与均线\n"
        "## 三、MACD 动能\n"
        "## 四、量价与换手\n"
        "## 五、关键价位与波动\n"
        "## 六、综合观察\n"
        "## 七、风险提示与观察清单\n\n"
        "要求：数据引用准确、结论与数据一致、不要过度解读；若数据不足请如实说明。\n\n"
        f"【行情数据】\n{context}"
    )


def call_llm(
    api_key: str,
    base_url: str,
    model: str,
    prompt: str,
    system_prompt: str = SYSTEM_PROMPT,
) -> str:
    """调用 OpenAI 兼容接口。异常向上抛，由调用方降级。"""
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 1600,
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    resp = requests.post(endpoint, json=payload, headers=headers, timeout=(10, 90))
    if resp.status_code >= 400:
        detail = resp.text[:200].replace("\n", " ")
        raise RuntimeError(f"大模型接口返回 {resp.status_code}：{detail}")
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("大模型接口未返回任何内容")
    content = (choices[0].get("message") or {}).get("content", "").strip()
    if not content:
        raise RuntimeError("大模型返回内容为空")
    return content


_AI_JOBS: Dict[str, Dict[str, Any]] = {}
_AI_JOBS_LOCK = threading.Lock()


def _start_ai_job(
    cfg: Dict[str, Any], prompt: str, fallback_report: str
) -> str:
    """在后台线程调用大模型，返回 job_id；主线程最多等待 15 秒。"""
    job_id = uuid.uuid4().hex
    with _AI_JOBS_LOCK:
        _AI_JOBS[job_id] = {"status": "running", "started": time.time()}

    def worker() -> None:
        started = time.time()
        try:
            report = call_llm(
                cfg["api_key"], cfg["base_url"], cfg["model"], prompt
            )
            engine = f"大模型 · {cfg['model']}"
            notice = ""
        except Exception as exc:  # noqa: BLE001
            report = fallback_report
            engine = "本地规则引擎（降级）"
            notice = "大模型调用失败，已自动降级：" + _human_error(exc)
        with _AI_JOBS_LOCK:
            _AI_JOBS[job_id].update({
                "status": "done",
                "report": report,
                "engine": engine,
                "notice": notice,
                "elapsed": time.time() - started,
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })

    threading.Thread(target=worker, daemon=True).start()
    return job_id


def local_analysis(metrics: Dict[str, Any]) -> str:
    """本地规则引擎：基于技术指标生成一份结构化的技术面报告。"""
    m = metrics
    price, ma5, ma20 = m["price"], m["ma5"], m["ma20"]
    dif, dea, macd, rsi = m["dif"], m["dea"], m["macd"], m["rsi14"]

    lines: List[str] = []
    lines.append("## 一、盘面速览")
    lines.append(
        f"- 标的：{m['name']}（{m['symbol']}）｜行业：{m['industry']}｜行情日期：{m['data_date']}"
    )
    lines.append(
        f"- 最新价 ¥{_fmt_price(price)}，涨跌幅 {_fmt_pct(m['change_pct'])}，"
        f"换手率 {_fmt_pct(m['turnover'], signed=False)}，量比 {_fmt_price(m['volume_ratio'], 2)}"
    )
    lines.append(f"- 数据来源：{m['data_source']}；抓取时间 {m['quote_time']}")

    lines.append("\n## 二、趋势与均线")
    if price and ma5 and ma20:
        pos = "上方" if price >= ma5 else "下方"
        lines.append(f"- 现价位于 MA5（{_fmt_price(ma5)}）{pos}，MA5 位于 MA20（{_fmt_price(ma20)}）"
                     f"{'上方' if ma5 >= ma20 else '下方'}。")
        if price > ma5 > ma20:
            lines.append("- 均线呈短期多头排列，短期趋势偏强；但需留意价格与 MA5 的乖离是否过大。")
        elif price < ma5 < ma20:
            lines.append("- 均线呈短期空头排列，短期趋势偏弱；关注是否在支撑位企稳。")
        else:
            lines.append("- 均线相互交织，趋势方向不明确，震荡特征明显。")
        if m["ma_cross"]:
            c = m["ma_cross"]
            lines.append(f"- 最近一次 MA5/MA20 交叉：{'金叉' if c['type'] == 'golden' else '死叉'}（{c['date']}）。")
        if m["price_vs_ma20"] is not None:
            lines.append(f"- 现价相对 MA20 偏离 {_fmt_pct(m['price_vs_ma20'])}。")
    else:
        lines.append("- 均线数据不足，暂无法判断趋势。")

    lines.append("\n## 三、MACD 动能")
    if dif is not None and dea is not None and macd is not None:
        relation = "位于零轴上方" if dif > 0 else "位于零轴下方"
        lines.append(f"- DIF {_fmt_price(dif, 3)}，DEA {_fmt_price(dea, 3)}，DIF {relation}。")
        if dif > dea:
            lines.append(f"- DIF 位于 DEA 之上，动能偏多；柱体为 {_fmt_price(macd, 3)}（多头），做多动能延续。")
        else:
            lines.append(f"- DIF 位于 DEA 之下，动能偏空；柱体为 {_fmt_price(macd, 3)}（空头），做空动能延续。")
        if m["macd_cross"]:
            c = m["macd_cross"]
            lines.append(f"- 最近一次 MACD 交叉：{'金叉' if c['type'] == 'golden' else '死叉'}（{c['date']}，"
                         f"{c['bars_ago']} 个交易日前）。")
    else:
        lines.append("- MACD 数据不足，暂无法判断。")

    lines.append("\n## 四、量价与换手")
    lines.append(
        f"- 今日成交量 {_fmt_volume(m['volume_hand'])}，成交额 {_fmt_amount(m['amount'])}，"
        f"换手率 {_fmt_pct(m['turnover'], signed=False)}。"
    )
    vr = m["volume_ratio"] if m["volume_ratio"] is not None else m["volume_ratio_5"]
    if vr is not None:
        if vr >= 1.5:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，明显放量，关注是突破放量还是高位分歧。")
        elif vr <= 0.7:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，明显缩量，交投清淡。")
        else:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，量能平稳。")

    lines.append("\n## 五、关键价位与波动")
    lines.append(f"- 20 日区间：{_fmt_price(m['low20'])} ~ {_fmt_price(m['high20'])}，"
                 f"当前区间位置约 {_fmt_price(m['pos20'], 1)}%。")
    lines.append(f"- 60 日区间：{_fmt_price(m['low60'])} ~ {_fmt_price(m['high60'])}。")
    if m["atr_pct"] is not None:
        lines.append(f"- 波动率（ATR14）：约 {_fmt_price(m['atr_pct'], 1)}%（相对价格），用于评估日内/隔日波动幅度。")
    if rsi is not None:
        if rsi >= 70:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于超买区，注意短期回调整理风险。")
        elif rsi <= 30:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于超卖区，可能随时出现技术性修复。")
        else:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于中性区间。")

    lines.append("\n## 六、综合观察")
    bulls, bears = 0, 0
    if price and ma5 and ma20 and price > ma5 > ma20:
        bulls += 1
    elif price and ma5 and ma20 and price < ma5 < ma20:
        bears += 1
    if dif is not None and dea is not None and dif > dea:
        bulls += 1
    elif dif is not None and dea is not None:
        bears += 1
    if rsi is not None and rsi >= 70:
        bears += 1
    elif rsi is not None and rsi <= 30:
        bulls += 1
    if vr is not None and vr >= 1.5 and m["change_pct"] is not None and m["change_pct"] > 0:
        bulls += 1
    summary = "偏多" if bulls > bears else ("偏空" if bears > bulls else "多空相对均衡")
    lines.append(f"- 从均线、MACD、RSI、量能等维度看，当前技术面整体{summary}。")
    lines.append("- 技术指标存在滞后性，需结合整体市场环境、公司基本面与自身风险承受能力综合判断。")

    lines.append("\n## 七、风险提示与观察清单")
    lines.append("- 若价格跌破 20 日低点并伴随放量，短期弱势可能延续，需控制风险。")
    lines.append("- 若价格接近 20 日高点但成交量未能有效放大，警惕假突破。")
    lines.append("- 以上内容由本地规则引擎根据历史行情自动生成，不构成任何投资建议。")

    return "\n".join(lines)


def generate_analysis(metrics: Dict[str, Any], df: pd.DataFrame, cfg: Dict[str, Any]) -> Tuple[str, str, str]:
    """返回 (报告, 引擎说明, 降级提示)。"""
    context = build_context(metrics, df)
    prompt = build_analysis_prompt(context)

    use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
    if not use_llm:
        return local_analysis(metrics), "本地规则引擎", ""

    try:
        report = call_llm(cfg["api_key"], cfg["base_url"], cfg["model"], prompt)
        return report, f"大模型 · {cfg['model']}", ""
    except Exception as exc:  # noqa: BLE001
        notice = "大模型调用失败，已自动降级为本地规则引擎：" + _human_error(exc)
        return local_analysis(metrics), "本地规则引擎（降级）", notice


# ---------------------------------------------------------------------------
# 持仓组合：技术扫描 / AI 诊断 / 页面
# ---------------------------------------------------------------------------
@st.cache_data(ttl=60, show_spinner=False)
def _scan_holdings(codes: Tuple[str, ...]) -> List[Dict[str, Any]]:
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


def build_portfolio_context(
    df: pd.DataFrame,
    summary: Dict[str, Any],
    scans: List[Dict[str, Any]],
    today_ops: Optional[List[Dict[str, Any]]] = None,
) -> str:
    weights = summary["weights"]
    rows = []
    for i, r in df.iterrows():
        w = float(weights.get(i, 0)) if len(weights) else 0.0
        code = r["代码"] or "代码待补"
        rows.append(
            f"- {r['名称']}（{code}）｜权重 {w:.2f}%｜盈亏 {_fmt_pct(r['盈亏比例'])}"
            f"｜类型 {r['资产类型']}｜板块 {r['板块']}"
        )
    tech_rows = []
    for s in scans:
        if s.get("错误"):
            tech_rows.append(f"- {s['名称']}（{s['代码']}）：扫描失败（{s['错误']}）")
        else:
            tech_rows.append(
                f"- {s['名称']}（{s['代码']}）：现价 {_fmt_price(s['最新价'])}，"
                f"今日 {_fmt_pct(s['今日涨跌'])}，MA5 {_fmt_price(s['MA5'])}，"
                f"MA20 {_fmt_price(s['MA20'])}，MACD {_fmt_price(s['MACD'], 3)}，"
                f"RSI {_fmt_price(s['RSI14'], 1)}；{s['技术信号']}"
            )
    sector_text = "；".join(
        f"{name} {pct:.1f}%" for name, pct in summary["sector_pct"].head(6).items()
    )
    ops_text = "\n".join(
        f"- 卖出 {op['name']}（{op['code']}）@{op['price']:.3f}，"
        f"现价 {_fmt_price(op.get('current'))}，卖后 {_fmt_pct(op.get('after_pct'))}，"
        f"技术信号：{op.get('signal') or '—'}"
        for op in (today_ops or [])
    ) or "- 今日无卖出记录"
    return f"""
【组合概况】数据快照：{summary['as_of']}
- 总仓位：{_fmt_pct(summary['position_ratio'], signed=False)}
- 浮动盈亏率：{_fmt_pct(summary['floating_pnl_pct'])}
- 当日盈亏率：{_fmt_pct(summary['day_pnl_pct'])}
- 前三大持仓集中度：{summary['top3']:.2f}%（第一大 {summary['top1']:.2f}%）
- 赫芬达尔指数 HHI：{summary['hhi']:.3f}
- 板块分布：{sector_text or '—'}
- 现金占比：{summary['cash'] / summary['total_assets'] * 100 if summary['total_assets'] else 0:.2f}%
- 其他资产占比：{summary['other_assets'] / summary['total_assets'] * 100 if summary['total_assets'] else 0:.2f}%

【持仓明细（按市值权重）】
{chr(10).join(rows)}

【已填代码标的技术面】
{chr(10).join(tech_rows) if tech_rows else '- 尚未填写可扫描的股票代码'}

说明：以上仅包含持仓权重、盈亏比例与技术指标，不包含账号、姓名、持仓数量和绝对金额。
""".strip()


PORTFOLIO_SYSTEM_PROMPT = (
    "你是一名严谨的 A 股组合风险与技术面分析助手。"
    "只依据用户提供的持仓权重、盈亏比例、板块分布和技术指标进行分析，"
    "严禁编造基本面、资金流向或未提供的数据。"
    "重点分析集中度、风格暴露、亏损结构、技术面强弱与风险，"
    "并对今日已卖出标的判断是否具备买回条件，区分“暂不买回 / 观察 / 可分批买回”。"
    "不要给出确定性收益承诺或具体买卖指令，用“观察 / 若…则…”的表述。"
    "输出中文 Markdown，并注明“不构成投资建议”。"
)


def local_portfolio_analysis(
    df: pd.DataFrame,
    summary: Dict[str, Any],
    scans: List[Dict[str, Any]],
    today_ops: Optional[List[Dict[str, Any]]] = None,
) -> str:
    lines: List[str] = []
    lines.append("## 一、组合结构")
    lines.append(
        f"- 总仓位约 {_fmt_pct(summary['position_ratio'], signed=False)}，"
        f"持仓 {len(df)} 只；前三大持仓合计占股票市值 {summary['top3']:.1f}%。"
    )
    lines.append(
        f"- 浮动盈亏率 {_fmt_pct(summary['floating_pnl_pct'])}，"
        f"当日盈亏率 {_fmt_pct(summary['day_pnl_pct'])}。"
    )
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = summary["sector_pct"].index[0]
        lines.append(f"- 第一大板块为「{top_sector}」，占股票市值 {summary['sector_pct'].iloc[0]:.1f}%。")

    lines.append("\n## 二、集中度与风格")
    lines.append(
        f"- 第一大持仓权重 {summary['top1']:.1f}%，前三大合计 {summary['top3']:.1f}%，"
        f"HHI 约 {summary['hhi']:.3f}。"
    )
    if summary["top3"] >= 70:
        lines.append("- 组合高度集中，净值波动大概率由少数重仓股主导，需重点关注重仓股的技术面与止损纪律。")
    elif summary["top3"] >= 45:
        lines.append("- 组合集中度偏高，建议关注重仓标的的相关性与板块暴露。")
    else:
        lines.append("- 组合集中度相对分散，单一持仓对整体净值影响有限。")
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = summary["sector_pct"].index[0]
        if summary["sector_pct"].iloc[0] >= 50:
            lines.append(f"- 「{top_sector}」板块权重超过 50%，存在明显的行业/主题集中风险。")

    lines.append("\n## 三、盈亏结构")
    losers = df[df["盈亏比例"] < 0]
    winners = df[df["盈亏比例"] > 0]
    lines.append(f"- 盈利标的 {len(winners)} 只，亏损标的 {len(losers)} 只。")
    if len(losers):
        worst = losers.sort_values("盈亏比例").iloc[0]
        lines.append(f"- 亏损比例最大的是「{worst['名称']}」，约 {_fmt_pct(worst['盈亏比例'])}。")
    if len(winners):
        best = winners.sort_values("盈亏比例", ascending=False).iloc[0]
        lines.append(f"- 盈利比例最大的是「{best['名称']}」，约 {_fmt_pct(best['盈亏比例'])}。")
    lines.append("- 盈亏比例基于持仓成本计算，未考虑交易费用、分红与税费。")

    lines.append("\n## 四、持仓技术面")
    if scans:
        for s in scans:
            if s.get("错误"):
                lines.append(f"- {s['名称']}（{s['代码']}）：扫描失败，暂无法判断。")
            else:
                lines.append(
                    f"- {s['名称']}（{s['代码']}）：现价 {_fmt_price(s['最新价'])}，"
                    f"今日 {_fmt_pct(s['今日涨跌'])}，RSI {_fmt_price(s['RSI14'], 1)}；"
                    f"{s['技术信号']}。"
                )
    else:
        lines.append("- 当前没有已填写代码的标的，暂无法做技术面扫描。")

    missing = int((df["代码"] == "").sum())
    if missing:
        lines.append(f"- 有 {missing} 只 ETF/基金未填写代码，未纳入技术面扫描。")

    lines.append("\n## 五、今日操作复盘与是否买回")
    if today_ops:
        for op in today_ops:
            after = _safe_float(op.get("after_pct"))
            signal = str(op.get("signal") or "")
            if after is None:
                view = "缺少现价，暂无法判断"
            elif after < -1:
                view = "卖后继续下跌，暂不买回"
            elif after > 1 and ("多头" in signal or "站上" in signal):
                view = "已收回卖出价且技术面偏多，可观察分批"
            else:
                view = "价格在卖出价附近，观察量能和均线确认"
            lines.append(
                f"- {op['name']}（{op['code']}）：卖出 {op['price']:.3f}，"
                f"现价 {_fmt_price(op.get('current'))}，卖后 {_fmt_pct(after)}；{view}。"
            )
    else:
        lines.append("- 今日没有卖出成交记录。")

    lines.append("\n## 六、观察清单")
    lines.append("- 关注前三大重仓股是否跌破 20 日低点，以及下跌时成交量是否放大。")
    lines.append("- 若组合单日跌幅持续大于指数，需检查重仓板块是否发生系统性走弱。")
    lines.append("- 若亏损标的出现 MACD 底背离或放量止跌，可再观察是否具备修复条件。")
    lines.append("- 以上为规则引擎基于当前快照的自动分析，不构成任何投资建议。")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 持仓更新：图片 OCR / 直接编辑 / CSV 导入
# ---------------------------------------------------------------------------
EDITABLE_PORTFOLIO_COLUMNS = ["代码", "持仓数量", "成本价"]


@st.cache_resource(show_spinner=False)
def _get_ocr_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def _ocr_number(text: str) -> Optional[float]:
    """解析 OCR 数字，兼容 691.464.85 / 219.258.00 这类千分位误识别。"""
    s = str(text).strip().replace("，", ",").replace("−", "-").replace("—", "-")
    s = s.replace("¥", "").replace("%", "").replace(",", "").strip()
    if s.count(".") >= 2:
        parts = s.split(".")
        if len(parts[-1]) == 2:  # 最后一个点后面是两位小数，前面的点是千分位
            s = "".join(parts[:-1]) + "." + parts[-1]
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _ocr_meta_from_items(
    items: List[Dict[str, Any]], width: int, height: int
) -> Dict[str, Any]:
    """从 OCR 文本框中提取总资产/市值/浮亏/可用/仓位。"""
    def find_value(label: str, x_min: float, x_max: float, y_limit: float) -> Optional[float]:
        labels = [
            it for it in items
            if label in it["text"] and it["cy"] < y_limit
        ]
        if not labels:
            return None
        lab = min(labels, key=lambda it: it["cy"])
        candidates = [
            it for it in items
            if lab["cy"] < it["cy"] <= lab["cy"] + 130
            and x_min <= it["x"] <= x_max
            and _ocr_number(it["text"]) is not None
        ]
        if not candidates:
            return None
        return _ocr_number(min(candidates, key=lambda it: it["cy"])["text"])

    meta: Dict[str, Any] = {}
    total = find_value("总资产", 0, width * 0.32, height * 0.35)
    if total is not None:
        meta["total_assets"] = total
    market = find_value("总市值", 0, width * 0.32, height * 0.42)
    if market is not None:
        meta["market_value"] = market
    pnl = find_value("浮动盈亏", width * 0.25, width * 0.6, height * 0.35)
    if pnl is not None:
        meta["floating_pnl"] = pnl
    cash = find_value("可用", width * 0.25, width * 0.6, height * 0.42)
    if cash is not None:
        meta["available_cash"] = cash
    for it in items:
        match = re.search(r"仓位\s*([\d.]+)\s*%", it["text"])
        if match:
            meta["position_ratio"] = _ocr_number(match.group(1))
            break
    if all(k in meta for k in ("total_assets", "market_value", "available_cash")):
        meta["other_assets"] = max(
            float(meta["total_assets"]) - float(meta["market_value"]) - float(meta["available_cash"]),
            0.0,
        )
    return meta


def _parse_ocr_holdings(
    result: Any, width: int, height: int, existing: pd.DataFrame
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """把 RapidOCR 结果按列位置还原成持仓表。"""
    items: List[Dict[str, Any]] = []
    for box, text, _score in (result or []):
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        items.append({
            "text": str(text).strip(),
            "x": min(xs), "x2": max(xs), "y": min(ys), "y2": max(ys),
            "cy": (min(ys) + max(ys)) / 2,
        })
    items.sort(key=lambda it: (it["cy"], it["x"]))
    if not items:
        return _empty_portfolio(), {}

    top, bottom = 0.0, float(height)
    for it in items:
        if "持仓股" in it["text"]:
            top = max(top, it["cy"] + 8)
        if "查看已清仓" in it["text"]:
            bottom = min(bottom, it["cy"] - 10)
    if top == 0:
        top = height * 0.25
    if bottom == height:
        bottom = height * 0.92

    stop_words = {
        "持仓股", "市值", "持仓/可用", "成本/现价", "人民币账户A股",
        "总资产", "浮动盈亏", "当日参考盈亏", "总市值", "可用", "可取",
        "逆回购", "转账", "持仓管理", "批量买入", "批量卖出", "止盈止损",
        "持仓资讯", "资产分析", "首页", "行情", "自选", "交易", "资讯", "理财",
    }
    names: List[Dict[str, Any]] = []
    for it in items:
        if not (top < it["cy"] < bottom):
            continue
        if it["x2"] > width * 0.28:
            continue
        text = it["text"]
        if not text or text in stop_words:
            continue
        if re.fullmatch(r"[\d\.,%+\-]+", text):
            continue
        if "查看" in text or "股票" in text:
            continue
        if names and abs(names[-1]["cy"] - it["cy"]) < 8:
            continue
        names.append(it)
    if not names:
        return _empty_portfolio(), _ocr_meta_from_items(items, width, height)

    name_map: Dict[str, pd.Series] = {}
    if existing is not None and not existing.empty:
        for _, row in existing.iterrows():
            key = str(row.get("名称", "")).strip()
            if key:
                name_map[key] = row

    rows: List[Dict[str, Any]] = []
    for index, name_it in enumerate(names):
        y0 = name_it["cy"]
        if index + 1 < len(names):
            y1 = names[index + 1]["cy"] - 5
        else:
            previous_gap = y0 - names[index - 1]["cy"] if index > 0 else 120
            y1 = min(bottom, y0 + max(previous_gap, 120))
        block = [it for it in items if y0 - 8 <= it["cy"] < y1]
        gap = max(60.0, y1 - y0)
        line2_start = y0 + max(35.0, gap * 0.25)

        values: Dict[str, Optional[float]] = {
            "pnl": None, "qty": None, "cost": None,
            "market": None, "pct": None, "avail": None, "price": None,
        }
        for it in block:
            if it is name_it:
                continue
            x = it["x"]
            if it["cy"] < line2_start:
                if 0.25 * width <= x < 0.55 * width:
                    values["pnl"] = _ocr_number(it["text"])
                elif 0.60 * width <= x < 0.78 * width:
                    values["qty"] = _ocr_number(it["text"])
                elif x >= 0.82 * width:
                    values["cost"] = _ocr_number(it["text"])
            else:
                if x < 0.30 * width:
                    values["market"] = _ocr_number(it["text"])
                elif 0.30 * width <= x < 0.55 * width:
                    values["pct"] = _ocr_number(it["text"])
                elif 0.60 * width <= x < 0.78 * width:
                    values["avail"] = _ocr_number(it["text"])
                elif x >= 0.82 * width:
                    values["price"] = _ocr_number(it["text"])

        if values["market"] is None and values["qty"] and values["price"]:
            values["market"] = values["qty"] * values["price"]
        if values["price"] is None and values["market"] and values["qty"]:
            values["price"] = values["market"] / values["qty"]
        if values["qty"] is None and values["market"] and values["price"]:
            values["qty"] = values["market"] / values["price"]
        if values["pnl"] is None and values["market"] and values["qty"] and values["cost"]:
            values["pnl"] = values["market"] - values["qty"] * values["cost"]
        if values["pct"] is None and values["pnl"] and values["qty"] and values["cost"]:
            values["pct"] = values["pnl"] / (values["qty"] * values["cost"]) * 100

        if not values["market"] and not values["qty"]:
            continue
        name = name_it["text"].strip()
        base = name_map.get(name)
        # OCR 偶尔会漏掉较小的数字（例如可用数量 0）；缺失字段用现有持仓补齐。
        if base is not None:
            for key, column in (
                ("qty", "持仓数量"), ("avail", "可用数量"), ("cost", "成本价"),
                ("price", "现价"), ("market", "市值"), ("pnl", "浮动盈亏"),
                ("pct", "盈亏比例"),
            ):
                if values[key] is None:
                    values[key] = _safe_float(base.get(column))
        code = str(base["代码"]) if base is not None else ""
        asset_type = str(base["资产类型"]) if base is not None else "ETF/基金"
        sector = str(base["板块"]) if base is not None else "—"
        rows.append({
            "代码": code,
            "名称": name,
            "持仓数量": values["qty"],
            "可用数量": values["avail"],
            "成本价": values["cost"],
            "现价": values["price"],
            "市值": values["market"],
            "浮动盈亏": values["pnl"],
            "盈亏比例": values["pct"],
            "资产类型": asset_type,
            "板块": sector,
            "备注": "图片识别，需核对",
        })

    return normalize_portfolio(pd.DataFrame(rows)), _ocr_meta_from_items(items, width, height)


@st.cache_data(ttl=3600, show_spinner=False)
def _ocr_holdings_image(image_bytes: bytes) -> Dict[str, Any]:
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        width, height = image.size
        engine = _get_ocr_engine()
        result, _ = engine(np.array(image))
        existing, _ = load_portfolio()
        df, meta = _parse_ocr_holdings(result, width, height, existing)
        raw_text = "\n".join(str(item[1]) for item in (result or []))
        return {
            "ok": True,
            "df": df,
            "meta": meta,
            "raw": raw_text,
            "count": len(df),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "df": _empty_portfolio(),
            "meta": {},
            "raw": "",
            "count": 0,
            "error": _human_error(exc, "图片识别"),
        }


def _enrich_portfolio(df: pd.DataFrame) -> pd.DataFrame:
    """只填代码/数量/成本时，自动补名称和现价。"""
    out = df.copy()
    for i, row in out.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        out.at[i, "代码"] = code
        data: Dict[str, Any] = {}
        try:
            res = _fetch_quote(code)
            if res.get("ok"):
                data = res.get("data", {})
        except Exception:  # noqa: BLE001
            data = {}
        if not str(row.get("名称") or "").strip():
            out.at[i, "名称"] = str(data.get("名称") or code)
        if _safe_float(row.get("现价")) is None:
            out.at[i, "现价"] = _positive_float(data.get("最新"))
    return out


def _save_portfolio_data(
    new_df: pd.DataFrame, meta: Dict[str, Any], source: str
) -> None:
    new_df = _enrich_portfolio(new_df)
    new_df = normalize_portfolio(new_df)
    if new_df.empty:
        cash = _safe_float(meta.get("available_cash")) or 0.0
        other = _safe_float(meta.get("other_assets")) or 0.0
        updated = dict(meta)
        updated.update({
            "market_value": 0.0,
            "floating_pnl": 0.0,
            "available_cash": cash,
            "other_assets": other,
            "total_assets": cash + other,
            "source": source,
            "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        save_portfolio(_empty_portfolio(), updated)
        return
    market_value = float(new_df["市值"].fillna(0).sum())
    if new_df["浮动盈亏"].notna().any():
        floating_pnl = float(new_df["浮动盈亏"].fillna(0).sum())
    else:
        floating_pnl = market_value - float(
            (new_df["持仓数量"].fillna(0) * new_df["成本价"].fillna(0)).sum()
        )
    cash = _safe_float(meta.get("available_cash")) or 0.0
    other_assets = _safe_float(meta.get("other_assets"))
    if other_assets is None:
        total_hint = _safe_float(meta.get("total_assets")) or (market_value + cash)
        other_assets = max(total_hint - market_value - cash, 0.0)
    updated = dict(meta)
    updated["market_value"] = market_value
    updated["floating_pnl"] = floating_pnl
    updated["available_cash"] = cash
    updated["other_assets"] = other_assets
    updated["total_assets"] = market_value + cash + other_assets
    updated["source"] = source
    updated["as_of"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_portfolio(new_df, updated)


def _editor_config() -> Dict[str, Any]:
    return {
        "代码": st.column_config.TextColumn("代码", help="6 位代码，必填", width="small"),
        "持仓数量": st.column_config.NumberColumn(
            "持仓数量", format="%.0f", min_value=0, width="small"
        ),
        "成本价": st.column_config.NumberColumn(
            "成本价", format="%.3f", min_value=0.0, width="small"
        ),
    }


def _render_image_import(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    st.caption(
        "上传券商持仓截图，本地 OCR 自动识别。识别结果会先进入可编辑表格，"
        "核对后再保存；图片不会上传到服务器。"
    )
    uploaded = st.file_uploader(
        "上传持仓截图",
        type=["png", "jpg", "jpeg", "webp"],
        key="portfolio_image_uploader",
    )
    if uploaded is None:
        st.info("支持常见券商 App 的持仓页截图；识别后请核对代码、数量和价格。")
        return

    st.image(uploaded, caption=uploaded.name, width=240)
    with st.spinner("正在识别图片中的持仓…"):
        ocr = _ocr_holdings_image(uploaded.getvalue())
    if not ocr["ok"]:
        st.error("图片识别失败：" + ocr["error"])
        st.info("可以切换到「直接编辑」手动填写，或使用 CSV 导入。")
        return
    if ocr["count"] == 0:
        st.warning("没有从图片中识别出持仓行，请换一张更清晰的截图，或使用手动编辑。")
        with st.expander("查看 OCR 原始文本"):
            st.text(ocr["raw"][:3000] or "（无文本）")
        return

    st.success(f"识别到 {ocr['count']} 行持仓，请核对后导入。")
    edited = st.data_editor(
        ocr["df"].reindex(columns=EDITABLE_PORTFOLIO_COLUMNS),
        num_rows="dynamic",
        width="stretch",
        hide_index=True,
        column_config=_editor_config(),
        key="ocr_portfolio_editor",
    )
    if st.button("导入识别结果", type="primary", key="import_ocr_result"):
        try:
            merged_meta = {**meta, **ocr["meta"]}
            _save_portfolio_data(edited, merged_meta, "图片识别导入")
            st.success("持仓已更新。")
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))
    with st.expander("查看 OCR 原始文本"):
        st.text(ocr["raw"][:4000])


def _classify_position(qty: Any, cost: Any) -> Optional[bool]:
    """True=自选，False=持仓，None=数量/成本只填了一个。"""
    q = _safe_float(qty)
    c = _safe_float(cost)
    if (q is None or q <= 0) and (c is None or c <= 0):
        return True
    if (q is not None and q > 0) and (c is not None and c > 0):
        return False
    return None


def _render_edit_existing(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    st.caption("改数量/成本价；数量清空（0）= 自选。删除：点行尾删除按钮，再点「保存修改」生效。")
    if df.empty:
        st.info("还没有持仓或自选，请切到「新增」添加。")
        return
    base = df.reindex(columns=["代码", "名称", "持仓数量", "成本价"]).copy()
    base["持仓数量"] = pd.to_numeric(base["持仓数量"], errors="coerce").fillna(0)
    base["成本价"] = pd.to_numeric(base["成本价"], errors="coerce").fillna(0)
    edited = st.data_editor(
        base,
        num_rows="delete",
        width="stretch",
        hide_index=True,
        column_order=["名称", "持仓数量", "成本价"],
        disabled=["名称"],
        column_config={
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "持仓数量": st.column_config.NumberColumn(
                "持仓数量", format="%.0f", min_value=0.0, width="small"
            ),
            "成本价": st.column_config.NumberColumn(
                "成本价", format="%.3f", min_value=0.0, width="small"
            ),
        },
        key="edit_existing_editor",
    )
    if st.button("保存修改", type="primary", key="save_edit_existing"):
        keep = edited.copy()
        for _, row in keep.iterrows():
            qty = _safe_float(row.get("持仓数量")) or 0.0
            cost = _safe_float(row.get("成本价")) or 0.0
            if qty > 0 and cost <= 0:
                st.error(
                    f"{row.get('名称')}：有持仓数量时必须填成本价；数量清空才是自选。"
                )
                return
        keep["代码"] = base.loc[keep.index, "代码"].values
        keep["名称"] = base.loc[keep.index, "名称"].values
        keep["自选"] = [
            (_safe_float(row.get("持仓数量")) or 0.0) <= 0
            for _, row in keep.iterrows()
        ]
        try:
            _save_portfolio_data(keep, meta, "编辑已有")
            st.success("已保存。")
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))


def _render_add_new(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    flash = st.session_state.pop("portfolio_flash", "")
    if flash:
        st.success(flash)
    st.caption("搜索并选择股票/ETF。勾选「加入自选」只需选代码；不勾选则数量和成本都必须填写。")
    selected: Optional[str] = None
    if SEARCHBOX_AVAILABLE:
        _render_add_stock_searchbox()
        selected = st.session_state.get("add_selected_code")
    else:
        manual = st.text_input("代码或名称", key="add_stock_manual")
        if manual.strip():
            matches = _stock_search_suggestions(manual)
            if matches:
                choice = st.selectbox(
                    "匹配结果", [m[0] for m in matches], key="add_stock_choice"
                )
                selected = dict(matches).get(choice)

    is_watch = st.checkbox(
        "加入自选（不填持仓数量和成本价）",
        value=False,
        key="add_is_watch",
    )
    qty = 0.0
    cost = 0.0
    if not is_watch:
        qty = st.number_input(
            "持仓数量",
            min_value=0.0,
            value=0.0,
            step=100.0,
            key="add_qty",
        )
        cost = st.number_input(
            "成本价",
            min_value=0.0,
            value=0.0,
            step=0.01,
            format="%.3f",
            key="add_cost",
        )

    if st.button("添加", type="primary", key="add_stock_btn"):
        code = _clean_stock_code(selected)
        if not code:
            st.error("请先搜索并选择股票/ETF，或直接输入 6 位代码。")
            return
        if is_watch:
            qty, cost = 0.0, 0.0
        else:
            if qty <= 0:
                st.error("不勾选「加入自选」时，持仓数量必须大于 0。")
                return
            if cost <= 0:
                st.error("不勾选「加入自选」时，成本价必须大于 0。")
                return

        name = code
        universe = _stock_universe()
        matched = universe[universe["代码"] == code]
        if not matched.empty:
            name = str(matched.iloc[0]["名称"])
        elif not df.empty:
            local = df[df["代码"] == code]
            if not local.empty:
                name = str(local.iloc[0]["名称"])

        new_row = {column: "" for column in PORTFOLIO_COLUMNS}
        new_row.update({
            "代码": code,
            "名称": name,
            "持仓数量": float(qty),
            "可用数量": float(qty),
            "成本价": float(cost),
            "现价": None,
            "市值": None if not is_watch else 0.0,
            "浮动盈亏": None if not is_watch else 0.0,
            "盈亏比例": None if not is_watch else 0.0,
            "资产类型": "ETF/基金" if code.startswith(("5", "1")) else "股票",
            "板块": "—",
            "备注": "",
            "自选": bool(is_watch),
        })
        base = df.copy()
        if not base.empty and (base["代码"] == code).any():
            idx = base.index[base["代码"] == code][0]
            for key, value in new_row.items():
                if key == "名称" and str(base.at[idx, "名称"]).strip():
                    continue
                base.at[idx, key] = value
        else:
            base = pd.concat([base, pd.DataFrame([new_row])], ignore_index=True)
        try:
            _save_portfolio_data(base, meta, "新增")
            st.session_state["portfolio_flash"] = (
                f"{'已加入自选' if is_watch else '已加入持仓'}：{name}（{code}）"
            )
            st.session_state.pop("add_selected_code", None)
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))


def _render_file_import(meta: Dict[str, Any]) -> None:
    st.caption("CSV/Excel 只需要三列：代码、持仓数量、成本价；数量和成本留空 = 自选。")
    template = pd.DataFrame(columns=EDITABLE_PORTFOLIO_COLUMNS).to_csv(index=False).encode("utf-8-sig")
    st.download_button(
        "下载 CSV 模板",
        data=template,
        file_name="portfolio_template.csv",
        mime="text/csv",
        key="portfolio_template_download",
    )
    uploaded = st.file_uploader(
        "选择持仓文件",
        type=["csv", "xlsx"],
        key="portfolio_file_uploader",
    )
    if uploaded is not None and st.button("导入并保存", key="portfolio_import_file"):
        try:
            if uploaded.name.lower().endswith(".csv"):
                raw = pd.read_csv(uploaded, dtype={"代码": str})
            else:
                raw = pd.read_excel(uploaded, dtype={"代码": str})
            _save_portfolio_data(raw, meta, f"导入文件：{uploaded.name}")
            st.success("持仓已更新。")
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("导入失败：" + _human_error(exc))


def _render_portfolio_update(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    st.subheader("✏️ 更新持仓")
    tab_edit, tab_add, tab_image, tab_file = st.tabs(
        ["编辑已有", "新增", "图片识别", "CSV / Excel"]
    )
    with tab_edit:
        _render_edit_existing(df, meta)
    with tab_add:
        _render_add_new(df, meta)
    with tab_image:
        _render_image_import(df, meta)
    with tab_file:
        _render_file_import(meta)


def _render_portfolio_update_sidebar() -> None:
    df, meta = load_portfolio()
    mode = st.radio(
        "方式",
        ["编辑已有", "新增", "图片识别", "CSV / Excel"],
        key="portfolio_update_mode_v2",
        horizontal=False,
    )
    if mode == "编辑已有":
        _render_edit_existing(df, meta)
    elif mode == "新增":
        _render_add_new(df, meta)
    elif mode == "图片识别":
        _render_image_import(df, meta)
    else:
        _render_file_import(meta)

# ---------------------------------------------------------------------------
# 分钟监控 + 聊天机器人提醒
# ---------------------------------------------------------------------------
class _MonitorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self.last_check = ""
        self.last_error = ""
        self.alerts: List[Dict[str, str]] = []
        self.last_prices: Dict[str, Optional[float]] = {}
        self.last_alert_at: Dict[tuple, float] = {}
        self.phase = ""
        self.active_bot = ""
        self.coil_pushed_for = ""


@st.cache_resource(show_spinner=False)
def _monitor_state() -> _MonitorState:
    """跨 Streamlit rerun 保留的监控状态。"""
    return _MonitorState()


_MONITOR_CONFIG_PATH = PORTFOLIO_DIR / "monitor_config.json"


def _load_monitor_config() -> Dict[str, Any]:
    try:
        if _MONITOR_CONFIG_PATH.exists():
            raw = json.loads(_MONITOR_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw.get("bots"), dict):
                return raw
            bot = str(raw.get("bot_kind") or "飞书")
            bot_cfg = {
                key: value
                for key, value in raw.items()
                if key not in ("bot_kind", "tested", "active_bot")
            }
            bot_cfg["tested"] = False
            migrated = {"bots": {bot: bot_cfg}, "active_bot": ""}
            _save_monitor_config(migrated)
            return migrated
    except Exception:  # noqa: BLE001
        pass
    return {"bots": {}, "active_bot": ""}


def _save_monitor_config(config: Dict[str, Any]) -> None:
    try:
        PORTFOLIO_DIR.mkdir(parents=True, exist_ok=True)
        _MONITOR_CONFIG_PATH.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def _normalize_webhook(url: Any) -> str:
    return re.sub(r"\s+", "", str(url or ""))


def _is_valid_webhook(url: Any) -> bool:
    return bool(re.match(r"^https?://[^\s]+$", _normalize_webhook(url)))


def _feishu_sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(
        string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _send_bot_message(
    kind: str, url: str, text: str, secret: str = ""
) -> None:
    url = _normalize_webhook(url)
    if not url:
        raise ValueError("Webhook URL 为空")
    if not _is_valid_webhook(url):
        raise ValueError("Webhook URL 格式不正确：需以 http:// 或 https:// 开头。")
    secret = str(secret or "").strip()

    if kind == "飞书":
        payload: Dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        if secret:
            timestamp = str(int(time.time()))
            payload["timestamp"] = timestamp
            payload["sign"] = _feishu_sign(secret, timestamp)
    elif kind == "钉钉":
        payload = {"msgtype": "text", "text": {"content": text}}
        if secret:
            timestamp = str(round(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{secret}"
            sign = base64.b64encode(
                hmac.new(
                    secret.encode("utf-8"),
                    string_to_sign.encode("utf-8"),
                    digestmod=hashlib.sha256,
                ).digest()
            ).decode("utf-8")
            separator = "&" if "?" in url else "?"
            url = (
                f"{url}{separator}timestamp={timestamp}"
                f"&sign={urllib.parse.quote_plus(sign)}"
            )
    elif kind == "企业微信":
        payload = {"msgtype": "text", "text": {"content": text}}
    else:
        payload = {"text": text}

    resp = requests.post(url, json=payload, timeout=10)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}：{resp.text[:160]}")
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        data = {}
    if kind == "飞书":
        code = data.get("code", data.get("StatusCode"))
        if code not in (0, None):
            raise RuntimeError(
                f"飞书返回错误 {code}：{data.get('msg') or data.get('StatusMessage') or resp.text[:160]}"
            )
    elif kind in ("企业微信", "钉钉"):
        code = data.get("errcode")
        if code not in (0, None):
            raise RuntimeError(
                f"{kind}返回错误 {code}：{data.get('errmsg') or resp.text[:160]}"
            )


def _parse_price_alerts(text: str) -> Dict[str, Dict[str, float]]:
    alerts: Dict[str, Dict[str, float]] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[,，\s]+", line)
        if len(parts) < 3:
            continue
        code = _clean_stock_code(parts[0])
        upper = _safe_float(parts[1])
        lower = _safe_float(parts[2])
        if code and (upper is not None or lower is not None):
            alerts[code] = {"upper": upper or 0.0, "lower": lower or 0.0}
    return alerts


def _alert_allowed(key: tuple, state: _MonitorState, cooldown_seconds: int = 1800) -> bool:
    now = time.time()
    with state.lock:
        last = float(state.last_alert_at.get(key, 0.0))
        if now - last < cooldown_seconds:
            return False
        state.last_alert_at[key] = now
        return True


_SIGNAL_CACHE: Dict[str, Dict[str, Any]] = {}
_SIGNAL_CACHE_LOCK = threading.Lock()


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


_INTRA_SIGNAL_LOCK = threading.Lock()
_INTRA_SIGNAL_CACHE: Dict[str, Dict[str, Any]] = {}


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


_TRADE_CAL_LOCK = threading.Lock()
_TRADE_CAL_CACHE: Dict[str, Any] = {"ts": 0.0, "dates": set()}


def _is_trade_day(day: date) -> bool:
    now = time.time()
    with _TRADE_CAL_LOCK:
        if now - float(_TRADE_CAL_CACHE["ts"]) < 86400:
            dates = _TRADE_CAL_CACHE["dates"]
            return day in dates if dates else day.weekday() < 5
    try:
        df = _call_with_timeout(ak.tool_trade_date_hist_sina, 15.0)
        dates = set(pd.to_datetime(df["trade_date"]).dt.date)
        with _TRADE_CAL_LOCK:
            _TRADE_CAL_CACHE["ts"] = now
            _TRADE_CAL_CACHE["dates"] = dates
        return day in dates if dates else day.weekday() < 5
    except Exception:  # noqa: BLE001
        with _TRADE_CAL_LOCK:
            _TRADE_CAL_CACHE["ts"] = now
            _TRADE_CAL_CACHE["dates"] = set()
        return day.weekday() < 5


def _monitor_phase(now: datetime) -> str:
    if not _is_trade_day(now.date()):
        return "非交易日"
    minutes = now.hour * 60 + now.minute
    if minutes < 9 * 60 + 30:
        return "盘前"
    if 9 * 60 + 30 <= minutes < 11 * 60 + 30:
        return "交易中"
    if 11 * 60 + 30 <= minutes < 13 * 60:
        return "午休"
    if 13 * 60 <= minutes < 15 * 60:
        return "交易中"
    return "已收盘"


def _market_open_now() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= minutes < 11 * 60 + 30) or (
        13 * 60 <= minutes < 15 * 60
    )


def _next_session_start(now: datetime) -> datetime:
    today = now.date()
    minutes = now.hour * 60 + now.minute
    if _is_trade_day(today):
        if minutes < 9 * 60 + 30:
            return now.replace(hour=9, minute=30, second=0, microsecond=0)
        if 11 * 60 + 30 <= minutes < 13 * 60:
            return now.replace(hour=13, minute=0, second=0, microsecond=0)
    for offset in range(1, 31):
        day = today + timedelta(days=offset)
        if _is_trade_day(day):
            return datetime.combine(day, datetime.min.time()).replace(hour=9)
    return now + timedelta(hours=1)


_ALERT_TH_CACHE: Dict[str, Dict[str, Any]] = {}


def _vol_stats(code: str) -> Dict[str, Any]:
    """个股波动统计：日阈值 + 5 日累计收益及其阈值（每天算一次）。"""
    day = datetime.now().strftime("%Y-%m-%d")
    key = f"stats:{code}"
    hit = _ALERT_TH_CACHE.get(key)
    if hit and hit["day"] == day:
        return hit["data"]
    out = {"daily_th": 3.0, "ret5": None, "w5_th": 10.0}
    try:
        import numpy as np

        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=400)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        df = _normalize_history(payload["data"])
        close = df["收盘"].astype(float)
        pct = close.pct_change().dropna() * 100
        if len(pct) >= 60:
            daily = float(np.percentile(pct.abs().tail(120), 95))
            out["daily_th"] = round(max(2.0, min(6.0, daily)), 1)
        r5 = close.pct_change(5).dropna() * 100
        if len(r5) >= 60:
            out["ret5"] = round(float(r5.iloc[-1]), 2)
            w5 = float(np.percentile(r5.abs().tail(120), 95))
            out["w5_th"] = round(max(5.0, min(15.0, w5)), 1)
    except Exception:  # noqa: BLE001
        pass
    _ALERT_TH_CACHE[key] = {"day": day, "data": out}
    return out


def _vol_threshold(code: str, floor: float = 2.0, cap: float = 6.0) -> float:
    """按个股自身波动定阈值：近 120 日 |涨跌| 的 95 分位，夹在 [floor, cap]。

    cap=6% 很关键：不封顶的话，高波动股（如连续跌停过的票）p95 会顶到 10%，
    等于“只有涨跌停才提醒”。封顶后按 6% 触发，再用放量/缩量给不同文案。
    """
    return _vol_stats(code)["daily_th"]


def _chg_alert_reason(chg: float, vr: Optional[float],
                      threshold: Optional[float] = None) -> str:
    """涨跌提醒文案：区分放量/缩量，给出是风险还是观察。"""
    direction = "涨" if chg > 0 else "跌"
    text = f"{direction}幅 {chg:+.2f}%"
    if threshold:
        text += f"（阈值 {threshold:.1f}%）"
    if vr is None:
        return text
    vol_tag = "放量" if vr >= 1.5 else "缩量"
    text += f"（{vol_tag}，量比 {vr:.1f}）"
    if chg < 0:
        text += "｜放量下跌，别急着接" if vol_tag == "放量" else "｜缩量下跌，先观察"
    elif vol_tag == "缩量":
        text += "｜缩量上涨，谨慎追"
    return text


def _acquire_instance_lock():
    """跨进程单实例锁：返回文件句柄，拿不到返回 None。"""
    try:
        import fcntl

        path = PORTFOLIO_DIR / "cache" / "monitor.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None
        return fh
    except Exception:  # noqa: BLE001
        return None


def _watch_codes(config: Dict[str, Any]) -> List[str]:
    """持仓类监控模式每次现读持仓，避免新增持仓后监控列表不更新。"""
    mode = str(config.get("watch_mode") or "")
    if mode.startswith(("我的持仓", "全市场精选")):
        try:
            df, _ = load_portfolio()
            codes = [_clean_stock_code(c) for c in df["代码"].tolist() if _clean_stock_code(c)]
            if codes:
                return codes
        except Exception:  # noqa: BLE001
            pass
    return list(config.get("codes") or [])


def _log_push(kind: str, code: str, ok: bool, detail: str = "") -> None:
    try:
        path = PORTFOLIO_DIR / "cache" / "push_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "kind": kind, "code": code, "ok": ok, "detail": detail[:120],
            }, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass



def _digest_row(code: str, quote: Dict[str, Any]) -> Dict[str, Any]:
    """汇总里的一行：现价、涨跌、信号、防守位。"""
    price = _positive_float(quote.get("最新"))
    chg = _safe_float(quote.get("涨幅"))
    name = str(quote.get("名称") or code)
    sig, score, pos, dstop, dpct = "—", 0, 0.0, None, None
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        df = calculate_indicators(_normalize_history(payload["data"]))
        r = sig2.evaluate(df, len(df) - 1, code=code, base_fn=evaluate_trade_signal)
        sig, score = r["signal"], r["score"]
        pos, dstop, dpct = r.get("position") or 0.0, r.get("defensive_stop"), r.get("defensive_pct")
    except Exception:  # noqa: BLE001
        pass
    return {"code": code, "name": name, "price": price, "chg": chg,
            "signal": sig, "score": score, "position": pos,
            "dstop": dstop, "dpct": dpct}


def _format_digest(rows: Dict[str, Dict[str, Any]], hold: List[str], watch: List[str],
                   picks: List[Dict[str, Any]], now: str) -> str:
    def line(code: str) -> str:
        r = rows.get(code)
        if not r:
            return f"  {code} 数据缺失"
        chg_val = r["chg"] if r["chg"] is not None else 0.0
        icon = "🟢" if chg_val > 0 else ("🔴" if chg_val < 0 else "⚪")
        chg = f"{chg_val:+.2f}%" if r["chg"] is not None else "  —  "
        px = f"{r['price']:.3f}" if r["price"] is not None else " — "
        sig = {"买点信号": "买点", "卖点信号": "卖点", "偏多观察": "偏多",
               "偏空观察": "偏空", "观望": "观望"}.get(r["signal"], r["signal"])
        extra = ""
        if r["signal"] == "买点信号" and r["position"]:
            extra = f" | 仓位{r['position'] * 100:.0f}%"
        elif r["dstop"]:
            extra = f" | 防守{r['dstop']:.3f}"
        return f"{icon} {code} {r['name'][:10]:<10} {px} {chg:>7} {sig}{r['score']:+d}{extra}"

    out: List[str] = [f"📊 STS 速览 {now}", ""]
    out.append(f"【持仓 {len(hold)}】")
    out += [line(c) for c in hold] or ["（空）"]
    out.append("")
    out.append(f"【自选 {len(watch)}】")
    out += [line(c) for c in watch[:6]] or ["（空）"]
    if len(watch) > 6:
        out.append(f"… 另 {len(watch) - 6} 只")
    out.append("")
    out.append(f"【推荐 {len(picks)}】")
    if picks:
        for p in picks:
            ind = p.get("industry") or {}
            ind_txt = ""
            if ind.get("available"):
                tag = "共振" if ind.get("resonance") else "孤立"
                ind_txt = f" | {ind['industry']}{ind['industry_pct']:+.1f}%({tag})"
            pos_txt = f"仓位{p['position'] * 100:.0f}%" if p.get("position") else "观察"
            out.append(f"🟢 {p['code']} {p['name'][:10]} {p['price']:.2f} {p['pct']:+.2f}% {pos_txt}{ind_txt}")
            out.append(f"     {p['reason'][:50]}")
    else:
        out.append("（本轮无）")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 盘前蓄势池 + 盘中起爆：五日定位置，当日抓拐点，资金/大盘一票否决
# ---------------------------------------------------------------------------
_COIL_BUILD_LOCK = threading.Lock()
_COIL_BUILD: Dict[str, Any] = {
    "for_date": "", "status": "idle", "started": 0.0, "last_attempt": 0.0,
    "scanned": 0, "total": 0, "error": "", "items": 0,
}


def _entry_rules(config: Dict[str, Any]) -> entry.EntryRules:
    """监控配置 → 起爆规则参数（所有阈值集中在 entry_rules.EntryRules）。"""
    return entry.rules_from_config(config)


_WATCH_SETUP_CACHE: Dict[str, Dict[str, Any]] = {}


def _watch_setup(code: str, rules: "entry.EntryRules") -> Optional[Dict[str, Any]]:
    """持仓/自选票的五日位置（每天算一次，供两级预警确定动态阈值）。"""
    if entry is None:
        return None
    day = date.today().isoformat()
    hit = _WATCH_SETUP_CACHE.get(code)
    if hit and hit.get("day") == day:
        return hit.get("data")
    data: Optional[Dict[str, Any]] = None
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        if payload.get("ok") and payload.get("data") is not None and not payload["data"].empty:
            df = entry.prepare_frame(_normalize_history(payload["data"]))
            now = datetime.now()
            as_of = now.date() if now.hour * 60 + now.minute < 15 * 60 else None
            metrics = entry.five_day_metrics(df, rules, as_of=as_of)
            data = entry.five_day_check(metrics, rules)
    except Exception:  # noqa: BLE001
        data = None
    _WATCH_SETUP_CACHE[code] = {"day": day, "data": data}
    return data


def _next_trade_day(day: date) -> date:
    for offset in range(1, 15):
        candidate = day + timedelta(days=offset)
        try:
            if _is_trade_day(candidate):
                return candidate
        except Exception:  # noqa: BLE001
            break
    return day + timedelta(days=1)


def _coil_target_date(now: Optional[datetime] = None) -> date:
    """收盘前建当天的池；15:10 之后建下一个交易日的池（等日线收盘数据落定）。"""
    now = now or datetime.now()
    if now.hour * 60 + now.minute >= 15 * 60 + 10:
        return _next_trade_day(now.date())
    return now.date()


def _prev_trade_day(day: date) -> date:
    for offset in range(1, 15):
        candidate = day - timedelta(days=offset)
        try:
            if _is_trade_day(candidate):
                return candidate
        except Exception:  # noqa: BLE001
            break
    return day - timedelta(days=1)


def _coil_history(
    code: str, allow_fetch: bool = True, required: Optional[date] = None
) -> Optional[pd.DataFrame]:
    """优先用本地日线缓存；缓存没到 ``required`` 那一天才联网补一次。"""
    df = coil_engine.read_cached_history(code)
    if df is not None and len(df) and required is not None:
        try:
            if pd.Timestamp(df["日期"].iloc[-1]).date() >= required:
                return df
        except Exception:  # noqa: BLE001
            pass
    if not allow_fetch:
        return df
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        if not payload.get("ok") or payload.get("data") is None or payload["data"].empty:
            return df
        return entry.prepare_frame(_normalize_history(payload["data"])) or df
    except Exception:  # noqa: BLE001
        return df


def _market_liquid_codes(
    config: Dict[str, Any], limit: int = 120
) -> Tuple[List[str], Dict[str, str]]:
    """全市场模式下的蓄势候选：先按成交额取流动性靠前的一批。

    这一步只为了把「五日筛」的候选从几百只本地缓存扩到全市场；盘前跑一次，
    20 秒左右，不阻塞页面。
    """
    if mkt_scanner is None:
        return [], {}
    try:
        universe = mkt_scanner.load_universe(
            exclude_gem=bool(config.get("exclude_gem", True))
        )
    except Exception:  # noqa: BLE001
        return [], {}
    codes = [u["code"] for u in universe]
    if not codes:
        return [], {}
    try:
        quotes = mkt_scanner.fetch_quotes(codes)
    except Exception:  # noqa: BLE001
        return [], {}
    names = {c: str(q.get("name") or "") for c, q in quotes.items()}
    ranked = sorted(
        (
            (q.get("amount") or 0.0, c)
            for c, q in quotes.items()
            if (q.get("price") or 0) >= 2.0
            and (q.get("amount") or 0) >= 5.0e7
        ),
        reverse=True,
    )
    selected = [c for _, c in ranked[:limit]]
    return selected, {c: names.get(c, "") for c in selected}


def _coil_candidate_codes(
    config: Dict[str, Any]
) -> Tuple[List[str], Dict[str, str]]:
    """候选顺序：持仓/自选 → 全市场流动性前列 → 最近选股 → 本地缓存。"""
    names: Dict[str, str] = {}
    ordered: List[str] = []
    seen: set = set()

    def add(codes: Any) -> None:
        for code in codes or []:
            code = str(code).zfill(6)
            if code and code not in seen:
                seen.add(code)
                ordered.append(code)
                names.setdefault(code, "")

    add(_watch_codes(config))
    market_mode = str(config.get("watch_mode") or "").startswith("全市场精选")
    if not market_mode:
        # 持仓/自选模式只盯自己的票，不把全市场池子塞进来
        return ordered, names

    if bool(config.get("coil_include_market", True)):
        liquid, liquid_names = _market_liquid_codes(
            config, limit=int(config.get("coil_market_codes", 120) or 120)
        )
        names.update({k: v for k, v in liquid_names.items() if v})
        add(liquid)

    scan_log = PORTFOLIO_DIR / "cache" / "scan_log.jsonl"
    if scan_log.exists():
        try:
            lines = scan_log.read_text("utf-8").strip().splitlines()[-60:]
            for line in reversed(lines):
                try:
                    add(json.loads(line).get("codes") or [])
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass

    try:
        files = sorted(
            CACHE_DIR.glob("history_*_qfq.csv"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in files[:600]:
            parts = path.stem.split("_")
            if len(parts) >= 2:
                add([parts[1]])
    except Exception:  # noqa: BLE001
        pass

    cap = max(20, int(config.get("coil_max_codes", 320) or 320))
    return ordered[:cap], names


def _coil_build_job(config: Dict[str, Any], for_date: date) -> None:
    try:
        rules = _entry_rules(config)
        params = entry.rules_to_dict(rules)
        codes, names = _coil_candidate_codes(config)
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "running", "total": len(codes),
                                "scanned": 0, "error": "", "items": 0})
        now = datetime.now()
        after_close = now.hour * 60 + now.minute >= 15 * 60
        as_of = None if after_close else now.date()
        # 盘前要求缓存至少到上一个交易日；收盘后要求包含今天
        required = now.date() if after_close else _prev_trade_day(now.date())
        deadline = time.monotonic() + float(config.get("coil_build_budget", 240) or 240)
        budget_fetches = int(config.get("coil_fetch_budget", 120) or 120)
        fetches = 0

        # 盘前尽量用最新收盘：缓存不到 required 就联网补，失败再退回缓存
        tolerance = required

        def hist(code: str) -> Optional[pd.DataFrame]:
            nonlocal fetches
            cached = coil_engine.read_cached_history(code)
            if cached is not None and len(cached):
                try:
                    last = pd.Timestamp(cached["日期"].iloc[-1]).date()
                    if last >= tolerance:
                        return cached
                except Exception:  # noqa: BLE001
                    pass
            if fetches >= budget_fetches or time.monotonic() > deadline - 5:
                # 没预算联网时，过期太久的缓存宁可不用
                if cached is not None and len(cached):
                    try:
                        if pd.Timestamp(cached["日期"].iloc[-1]).date() < required - timedelta(days=4):
                            return None
                    except Exception:  # noqa: BLE001
                        return None
                return cached
            fetches += 1
            df = _coil_history(code, allow_fetch=True, required=required)
            if df is not None and len(df):
                try:
                    # 过期太久的数据不参与筛选，宁可少一只，也别用上上周的箱体
                    if pd.Timestamp(df["日期"].iloc[-1]).date() < required - timedelta(days=4):
                        return None
                except Exception:  # noqa: BLE001
                    pass
            return df

        def progress(done: int, total: int) -> None:
            with _COIL_BUILD_LOCK:
                _COIL_BUILD["scanned"] = done
                _COIL_BUILD["total"] = total

        partial: List[Dict[str, Any]] = []

        def on_item(item: Dict[str, Any]) -> None:
            """找到一个就先落盘一个，开盘头几分钟就能开始判起爆。"""
            partial.append(item)
            coil_engine.save_pool({
                "for_date": for_date.isoformat(),
                "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "params": params,
                "scanned": len(partial),
                "candidates": len(codes),
                "partial": True,
                "items": sorted(partial, key=lambda x: x.get("score") or 0, reverse=True),
            })

        result = coil_engine.build_rows(
            codes, hist, rules=rules, names=names, as_of=as_of,
            deadline=deadline, progress=progress, on_item=on_item,
        )
        # 缓存里只有代码的票，补一次批量行情拿名称（一次请求，很便宜）
        if result["items"] and mkt_scanner is not None:
            try:
                item_quotes = mkt_scanner.fetch_quotes(
                    [it["code"] for it in result["items"]]
                )
                for it in result["items"]:
                    if not it.get("name"):
                        it["name"] = str(
                            (item_quotes.get(it["code"]) or {}).get("name") or ""
                        )
            except Exception:  # noqa: BLE001
                pass
        pool = {
            "for_date": for_date.isoformat(),
            "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "params": params,
            "scanned": result["scanned"],
            "missing": result["missing"],
            "candidates": len(codes),
            "items": result["items"],
        }
        coil_engine.save_pool(pool)
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "done", "items": len(result["items"])})
    except Exception as exc:  # noqa: BLE001
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "error", "error": _human_error(exc)})


def _ensure_coil_pool(config: Dict[str, Any], force: bool = False) -> Optional[Dict[str, Any]]:
    """每天建一次池；盘前/盘中/收盘后都可以触发，后台线程跑。"""
    if coil_engine is None or not bool(config.get("ignition_enabled", True)):
        return None
    now = datetime.now()
    target = _coil_target_date(now)
    pool = coil_engine.load_pool()
    if not force and str(pool.get("for_date") or "") == target.isoformat():
        return pool
    with _COIL_BUILD_LOCK:
        if _COIL_BUILD.get("status") == "running":
            return pool
        if (
            not force
            and _COIL_BUILD.get("status") == "error"
            and time.time() - float(_COIL_BUILD.get("last_attempt") or 0) < 600
        ):
            return pool
        _COIL_BUILD.update({
            "status": "running", "for_date": target.isoformat(),
            "started": time.time(), "last_attempt": time.time(),
            "scanned": 0, "total": 0, "error": "", "items": 0,
        })
    threading.Thread(
        target=_coil_build_job, args=(dict(config), target), daemon=True
    ).start()
    return pool


def _quote_from_market(q: Dict[str, Any]) -> Dict[str, Any]:
    """scanner 批量行情 → app 的中文行情字段。"""
    float_mv = q.get("float_mv")
    return {
        "名称": q.get("name"), "最新": q.get("price"), "昨收": q.get("prev_close"),
        "今开": q.get("open"), "最高": q.get("high"), "最低": q.get("low"),
        "涨幅": q.get("pct"), "金额": q.get("amount"), "总手": q.get("volume"),
        "量比": q.get("vr"),
        "流通市值": float_mv * 1e8 if float_mv is not None else None,
    }


def _fetch_watch_quotes(codes: List[str]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """池子可能有上百只，用批量行情（80 只/批），别一只一只打。"""
    quotes: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    if not codes:
        return quotes, errors
    batch: Dict[str, Dict[str, Any]] = {}
    if len(codes) > 8 and mkt_scanner is not None:
        try:
            batch = mkt_scanner.fetch_quotes(codes)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"批量行情失败：{_human_error(exc)}")
    if batch:
        for code, q in batch.items():
            quotes[code] = _quote_from_market(q)
        missing = [c for c in codes if c not in quotes][:20]
    else:
        missing = list(codes)
    for code in missing:
        try:
            quotes[code] = _fetch_tencent_quote(code)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {_human_error(exc)}")
    return quotes, errors


def _monitor_loop(config: Dict[str, Any], state: _MonitorState) -> None:
    _lock = _acquire_instance_lock()
    if _lock is None:
        with state.lock:
            state.running = False
            state.last_error = "已有另一个监控实例在运行，本实例退出"
        print("[monitor] 已有实例在运行，退出", flush=True)
        return
    interval = max(1, int(config.get("interval", 1)))
    codes = _watch_codes(config)
    price_alerts = config.get("price_alerts", {})
    scan_enabled = str(config.get("watch_mode") or "") .startswith("全市场精选")
    push_mode = str(config.get("push_mode") or "event")
    digest_mode = push_mode == "digest"  # digest=定时汇总；event=事件触发
    alert_cooldown = max(5, int(config.get("alert_cooldown_min", 60))) * 60
    signal_cooldown = max(5, int(config.get("signal_cooldown_min", 60))) * 60
    digest_every = max(5, int(config.get("digest_interval", 30))) * 60
    last_digest = 0.0
    latest_picks: List[Dict[str, Any]] = []
    scan_every = max(5, int(config.get("scan_interval", 15))) * 60
    last_scan = 0.0

    while not state.stop.is_set():
        phase = _monitor_phase(datetime.now())
        with state.lock:
            state.phase = phase
        try:
            _hb = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
            _hb.parent.mkdir(parents=True, exist_ok=True)
            _hb.write_text(json.dumps({
                "ts": time.time(),
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "phase": phase,
                "bot": str(config.get("bot_kind") or ""),
            }, ensure_ascii=False), "utf-8")
        except Exception:  # noqa: BLE001
            pass
        # 盘前/盘中/收盘后都可以建池：后台线程，不阻塞监控
        if phase in ("盘前", "交易中", "已收盘"):
            try:
                _ensure_coil_pool(config)
            except Exception:  # noqa: BLE001
                pass
        # 盘前把观察池推一次，让人知道今天在等哪几只
        _minute_now = datetime.now().hour * 60 + datetime.now().minute
        if (phase in ("盘前", "交易中") and _minute_now < 10 * 60
                and not digest_mode and coil_engine is not None
                and bool(config.get("ignition_enabled", True))):
            try:
                _pool = coil_engine.load_pool()
                _today = date.today().isoformat()
                _items = _pool.get("items") or []
                with state.lock:
                    _need_push = state.coil_pushed_for != _today
                if (_need_push and _items
                        and str(_pool.get("for_date") or "") == _today
                        and _COIL_BUILD.get("status") != "running"):
                    _pool_msg = coil_engine.pool_message(
                        _pool, rules=_entry_rules(config)
                    )
                    try:
                        _send_bot_message(
                            config.get("bot_kind", "自定义 Webhook"),
                            config.get("webhook", ""),
                            _pool_msg,
                            config.get("bot_secret", ""),
                        )
                        _log_push("蓄势池", "-", True)
                    except Exception as exc:  # noqa: BLE001
                        _log_push("蓄势池", "-", False, _human_error(exc))
                        with state.lock:
                            state.last_error = "蓄势池推送失败：" + _human_error(exc)
                    _pushed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with state.lock:
                        state.coil_pushed_for = _today
                        state.alerts.append({"time": _pushed_at, "message": _pool_msg})
                        state.alerts = state.alerts[-50:]
            except Exception:  # noqa: BLE001
                pass
        if phase != "交易中":
            target = _next_session_start(datetime.now())
            wait = max(1.0, (target - datetime.now()).total_seconds())
            if phase == "盘前":
                wait = min(wait, 60.0)   # 盘前每分钟醒一次：建池失败可重试、心跳不中断
            elif phase == "已收盘" and datetime.now().hour < 17:
                wait = min(wait, 300.0)  # 收盘后再给几次建池重试机会
            state.stop.wait(wait)
            continue

        watch_codes = _watch_codes(config)
        codes = list(watch_codes)
        watch_set = set(watch_codes)
        rules = _entry_rules(config) if entry is not None else None
        regime: Optional[Dict[str, Any]] = None
        if sig2 is not None:
            try:
                regime = sig2.index_regime()
            except Exception:  # noqa: BLE001
                regime = None
        coil_pool: Dict[str, Any] = {}
        coil_index: Dict[str, Dict[str, Any]] = {}
        if coil_engine is not None and bool(config.get("ignition_enabled", True)):
            try:
                coil_pool = coil_engine.load_pool()
                if str(coil_pool.get("for_date") or "") == date.today().isoformat():
                    coil_index = coil_engine.pool_map(coil_pool)
                    codes = list(dict.fromkeys(codes + list(coil_index.keys())))
                else:
                    coil_pool, coil_index = {}, {}
            except Exception:  # noqa: BLE001
                coil_pool, coil_index = {}, {}
        errors: List[str] = []
        quotes, fetch_errors = _fetch_watch_quotes(codes)
        errors.extend(fetch_errors)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with state.lock:
            state.last_check = now
            state.last_error = "；".join(errors[:3])
            state.last_prices = {
                code: _safe_float(q.get("最新")) for code, q in quotes.items()
            }

        for code, quote in (quotes.items() if not digest_mode else []):
            name = str(quote.get("名称") or code)
            price = _positive_float(quote.get("最新"))
            chg = _safe_float(quote.get("涨幅"))
            chg_text = f"{chg:+.2f}%" if chg is not None else "—"
            _entry_recent = False
            with state.lock:
                _last_entry = max(
                    (
                        float(state.last_alert_at.get((code, "entry", act), 0.0))
                        for act in ("buy", "observe", "overheat")
                    ),
                    default=0.0,
                )
                _entry_recent = (time.time() - _last_entry) < 30 * 60

            # ---- 起爆 / 低吸：五日定位置 + 当日拐点 + 资金/大盘否决 ----
            _entry_sent = False
            if entry is not None and price is not None:
                setup = coil_index.get(code)
                if setup is None and code in watch_set:
                    setup = _watch_setup(code, rules)
                try:
                    trig = entry.intraday_trigger(quote, setup, rules, datetime.now())
                    fund = None
                    # 只有「五日通过 + 一级触发」才查资金，避免给几百只池内票打接口
                    if trig.get("level") == 1 and setup and setup.get("passed"):
                        try:
                            import fund_flow as _ff
                            fund = _ff.fetch(code)
                        except Exception:  # noqa: BLE001
                            fund = None
                    decision = entry.decide(
                        quote, setup, fund, regime, rules, datetime.now()
                    )
                    action = str(decision.get("action") or "none")
                    if action in ("buy", "observe", "overheat"):
                        cooldown = max(5, int(rules.cooldown_min)) * 60
                        if _alert_allowed(
                            (code, "entry", action), state, cooldown_seconds=cooldown
                        ):
                            message = entry.entry_message(
                                decision, code, name, setup, datetime.now(), rules
                            )
                            if message:
                                try:
                                    _send_bot_message(
                                        config.get("bot_kind", "自定义 Webhook"),
                                        config.get("webhook", ""),
                                        message,
                                        config.get("bot_secret", ""),
                                    )
                                    _log_push(
                                        "过热" if action == "overheat" else "起爆",
                                        code, True,
                                    )
                                    with state.lock:
                                        state.alerts.append(
                                            {"time": now, "message": message}
                                        )
                                        state.alerts = state.alerts[-50:]
                                    _entry_sent = True
                                except Exception as exc:  # noqa: BLE001
                                    _log_push(
                                        "起爆", code, False, _human_error(exc)
                                    )
                                    with state.lock:
                                        state.last_error = (
                                            "起爆推送失败：" + _human_error(exc)
                                        )
                    elif action == "reject":
                        gate = decision.get("gate") or {}
                        if _alert_allowed(
                            (code, "entry_reject"), state, cooldown_seconds=3600
                        ):
                            reasons = "；".join((gate.get("reasons") or [])[:2])
                            _log_push("起爆拦截", code, True, reasons)
                            with state.lock:
                                state.alerts.append({
                                    "time": now,
                                    "message": f"【STS 拦截】{name}（{code}）{reasons or '未通过风控'}",
                                })
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "起爆判断失败：" + _human_error(exc)
            if _entry_sent:
                _entry_recent = True

            # ---- 下跌风险：保留原「按个股波动」自适应阈值 ----
            key: Optional[tuple] = None
            reason = ""
            if (price is not None and chg is not None and chg < 0
                    and code in watch_set):
                th: Optional[float] = None
                try:
                    th = _vol_threshold(code)
                except Exception:  # noqa: BLE001
                    th = 3.0
                vr = _safe_float(quote.get("量比"))
                if th is not None and abs(chg) >= th:
                    if not (config.get("drop_alert_only_volume")
                            and vr is not None and vr < 1.5):
                        key = (code, "chg", "跌")
                        reason = _chg_alert_reason(chg, vr, th)
            pa = price_alerts.get(code) or {}
            if price is not None:
                if pa.get("upper") and price >= float(pa["upper"]):
                    key = (code, "upper", f"{float(pa['upper']):.2f}")
                    reason = f"价格 {price:.2f} 突破上限 {float(pa['upper']):.2f}"
                elif pa.get("lower") and price <= float(pa["lower"]):
                    key = (code, "lower", f"{float(pa['lower']):.2f}")
                    reason = f"价格 {price:.2f} 跌破下限 {float(pa['lower']):.2f}"

            if key is not None and _alert_allowed(key, state, cooldown_seconds=alert_cooldown):
                message = (
                    f"【STS 监控】{now}\n"
                    f"{name}（{code}）最新 {price:.2f}，涨跌幅 {chg_text}\n"
                    f"触发：{reason}"
                )
                try:
                    _send_bot_message(
                        config.get("bot_kind", "自定义 Webhook"),
                        config.get("webhook", ""),
                        message,
                        config.get("bot_secret", ""),
                    )
                    _log_push("涨跌提醒", code, True)
                    with state.lock:
                        state.alerts.append({"time": now, "message": message})
                        state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    _log_push("涨跌提醒", code, False, _human_error(exc))
                    with state.lock:
                        state.last_error = "发送失败：" + _human_error(exc)

            # ---- 5 日累计异动（慢跌/慢涨也能发现）----
            if price is not None and not digest_mode and code in watch_set:
                try:
                    _st = _vol_stats(code)
                    _r5 = _st.get("ret5")
                    if _r5 is not None and abs(_r5) >= _st["w5_th"]:
                        _k5 = (code, "w5", "涨" if _r5 > 0 else "跌")
                        if _alert_allowed(_k5, state, cooldown_seconds=4 * 3600):
                            _m5 = (
                                f"【STS 5日异动】{now}\n"
                                f"{name}（{code}）{price:.2f}，今日 {chg_text}\n"
                                f"5日累计 {_r5:+.2f}%（该股5日阈值 {_st['w5_th']:.1f}%）"
                            )
                            _send_bot_message(
                                config.get("bot_kind", "自定义 Webhook"),
                                config.get("webhook", ""),
                                _m5,
                                config.get("bot_secret", ""),
                            )
                            _log_push("5日异动", code, True)
                            with state.lock:
                                state.alerts.append({"time": now, "message": _m5})
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "5日异动判断失败：" + _human_error(exc)

            if ((not digest_mode) and config.get("signal_enabled")
                    and price is not None and code in watch_set
                    and not _entry_recent):
                try:
                    snap = _get_signal_snapshot(code)
                    intra_snap = _intraday_signal_snapshot(code, quote)
                    sig = evaluate_combined_signal(price, snap, intra_snap, chg)
                    if sig["signal"] in ("买点信号", "卖点信号"):
                        sig_key = (code, "signal", sig["signal"])
                        if _alert_allowed(sig_key, state, cooldown_seconds=signal_cooldown):
                            detail_parts = []
                            if intra_snap:
                                vol_ratio = _safe_float(intra_snap.get("vol_ratio"))
                                flow = _safe_float(intra_snap.get("flow_large_total"))
                                rsi = _safe_float(intra_snap.get("rsi"))
                                if vol_ratio is not None:
                                    detail_parts.append(f"量比 {vol_ratio:.2f}")
                                if flow is not None:
                                    detail_parts.append(f"大单净额 {flow / 1e8:+.2f}亿")
                                if rsi is not None:
                                    detail_parts.append(f"分时RSI {rsi:.1f}")
                                volume_compare = _safe_float(
                                    intra_snap.get("volume_compare")
                                )
                                if volume_compare is not None:
                                    detail_parts.append(f"成交对比 {volume_compare:.2f}倍")
                                five_position = _safe_float(
                                    intra_snap.get("five_position")
                                )
                                if five_position is not None:
                                    detail_parts.append(f"5日位置 {five_position:.0f}%")
                                cycle_position = _safe_float(sig.get("cycle_position"))
                                if cycle_position is not None:
                                    detail_parts.append(f"60日位置 {cycle_position:.0f}%")
                                regime = str(sig.get("regime") or "")
                                if regime:
                                    detail_parts.append(regime)
                            detail_text = "；".join(detail_parts)
                            sig_message = (
                                f"【STS 买卖点】{now}\n"
                                f"{name}（{code}）最新 {price:.2f}，涨跌幅 {chg_text}\n"
                                f"综合判断：{sig['signal']}（评分 {sig['score']:+d}）\n"
                                + "\n".join(sig["reasons"][:8])
                            )
                            if detail_text:
                                sig_message += f"\n分时：{detail_text}"
                            _send_bot_message(
                                config.get("bot_kind", "自定义 Webhook"),
                                config.get("webhook", ""),
                                sig_message,
                                config.get("bot_secret", ""),
                            )
                            with state.lock:
                                state.alerts.append(
                                    {"time": now, "message": sig_message}
                                )
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "买卖点判断失败：" + _human_error(exc)

        # ---- 三合一汇总推送（持仓 / 自选 / 优质股）----
        if digest_mode and time.time() - last_digest >= digest_every:
            last_digest = time.time()
            try:
                pf, _meta = load_portfolio()
                hold = [str(r["代码"]).zfill(6) for _, r in pf.iterrows()
                        if (_safe_float(r.get("持仓数量")) or 0) > 0]
                watch = [str(r["代码"]).zfill(6) for _, r in pf.iterrows()
                         if (_safe_float(r.get("持仓数量")) or 0) <= 0 and str(r["代码"]).strip()]
                rows = {c: _digest_row(c, quotes.get(c) or {}) for c in list(dict.fromkeys(hold + watch))}
                message = _format_digest(rows, hold, watch, latest_picks, now)
                _send_bot_message(
                    config.get("bot_kind", "自定义 Webhook"),
                    config.get("webhook", ""),
                    message,
                    config.get("bot_secret", ""),
                )
                _log_push("汇总", "-", True)
                with state.lock:
                    state.alerts.append({"time": now, "message": message})
                    state.alerts = state.alerts[-50:]
            except Exception as exc:  # noqa: BLE001
                _log_push("汇总", "-", False, _human_error(exc))
                with state.lock:
                    state.last_error = "汇总推送失败：" + _human_error(exc)

        # ---- 全市场选股扫描（每 N 分钟一次，仅盘中 9:30–14:55）----
        _now_min = datetime.now().hour * 60 + datetime.now().minute
        _in_scan_window = _market_open_now() and _now_min < 14 * 60 + 55
        if (scan_enabled and mkt_scanner is not None and _in_scan_window
                and time.time() - last_scan >= scan_every):
            last_scan = time.time()
            _scan_t0 = time.time()
            try:
                picks = mkt_scanner.scan_picks(
                    top=3, exclude_gem=bool(config.get("exclude_gem", True))
                )
                _elapsed = time.time() - _scan_t0
                # 扫描过慢或已收盘，结果作废（避免收盘后才推送）
                if _elapsed > 120 or not _market_open_now():
                    with state.lock:
                        state.last_error = f"扫描耗时 {_elapsed:.0f}s 且已非盘中，结果已丢弃"
                    picks = []
                try:
                    import json as _json
                    _log = PORTFOLIO_DIR.parent / "data" / "cache" / "scan_log.jsonl"
                    with _log.open("a", encoding="utf-8") as fh:
                        fh.write(_json.dumps({
                            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "elapsed": round(time.time() - _scan_t0, 1),
                            "phase": state.phase, "picks": len(picks),
                            "codes": [p["code"] for p in picks],
                        }, ensure_ascii=False) + "\n")
                except Exception:  # noqa: BLE001
                    pass
                if digest_mode:
                    latest_picks = picks
                else:
                    for pick in picks:
                        key = (pick["code"], "pick", pick.get("date") or datetime.now().strftime("%Y-%m-%d"))
                        if not _alert_allowed(key, state, cooldown_seconds=6 * 3600):
                            continue
                        _pct = _safe_float(pick.get("pct")) or 0.0
                        _retrace = _safe_float(pick.get("retrace"))
                        _fund_net = _safe_float((pick.get("fund") or {}).get("main_net"))
                        # 与起爆规则对齐：未到启动区不推 / 过热禁追 / 资金净流出拦截
                        if _pct < rules.l1_min:
                            _log_push(
                                "选股拦截", pick["code"], True,
                                f"涨幅 {_pct:.1f}% 未到启动区 {rules.l1_min:.1f}%",
                            )
                            continue
                        if _pct >= rules.l2_chg or (
                            _retrace is not None and _retrace >= rules.l2_retrace
                        ):
                            message = (
                                f"【STS 过热禁追】{now}\n"
                                f"{pick.get('name') or pick.get('code')}（{pick['code']}）"
                                f"{(_safe_float(pick.get('price')) or 0):.2f}　{_pct:+.2f}%\n"
                                "⚠️ 情绪过热，仅限持仓者观察止盈，严禁新开仓"
                            )
                        elif _fund_net is not None and _fund_net <= 0:
                            _log_push("选股拦截", pick["code"], True, "主力净流出")
                            continue
                        else:
                            message = mkt_scanner.message_for(pick)
                            if bool(config.get("ignition_enabled", True)):
                                message = message.replace(
                                    "【STS 选股】", "【STS 选股观察】", 1
                                )
                            if _pct > rules.l1_max and rules.window_only:
                                message += "\n⚠️ 已过一级启动区（>3.8%），不追高，等回踩"
                            if regime and (
                                regime.get("state") == "risk_off"
                                or regime.get("long_trend") == "down"
                            ) and "中长期下降趋势" not in message:
                                message += "\n⚠️ 大盘 risk_off：仅观察，禁止开新仓"
                        _send_bot_message(
                            config.get("bot_kind", "自定义 Webhook"),
                            config.get("webhook", ""),
                            message,
                            config.get("bot_secret", ""),
                        )
                        _log_push("选股", pick["code"], True)
                        with state.lock:
                            state.alerts.append({"time": now, "message": message})
                            state.alerts = state.alerts[-50:]
            except Exception as exc:  # noqa: BLE001
                with state.lock:
                    state.last_error = "选股扫描失败：" + _human_error(exc)

        state.stop.wait(interval * 60)


def _start_monitor(config: Dict[str, Any]) -> None:
    state = _monitor_state()
    state.stop.clear()
    with state.lock:
        state.running = True
        state.last_error = ""
        state.last_check = ""
        state.alerts = []
        state.last_alert_at = {}
        state.phase = ""
        state.active_bot = str(config.get("bot_kind", "") or "")
    state.thread = threading.Thread(
        target=_monitor_loop, args=(dict(config), state), daemon=True
    )
    state.thread.start()


def _stop_monitor() -> None:
    state = _monitor_state()
    state.stop.set()
    with state.lock:
        state.running = False
        state.active_bot = ""


def _render_coil_pool_panel() -> None:
    if coil_engine is None:
        return
    st.divider()
    st.markdown("**⚡ 蓄势观察池（盘前五日筛选）**")
    pool = coil_engine.load_pool()
    items = pool.get("items") or []
    st.caption(
        f"有效期 {pool.get('for_date') or '—'} · 构建 {pool.get('built_at') or '—'} · "
        f"入池 {len(items)} 只 / 扫描 {pool.get('scanned') or 0} 只"
    )
    with _COIL_BUILD_LOCK:
        build = dict(_COIL_BUILD)
    if build.get("status") == "running":
        st.info(f"后台构建中：已扫描 {build.get('scanned', 0)}/{build.get('total', 0)} 只…")
    elif build.get("status") == "error":
        st.warning("上次构建失败：" + str(build.get("error") or ""))

    if items:
        rows = [
            {
                "代码": it.get("code"),
                "名称": it.get("name") or "—",
                "蓄势分": it.get("score"),
                "MA5偏离%": (it.get("metrics") or {}).get("ma5_dev"),
                "5日位置%": (it.get("metrics") or {}).get("pos5"),
                "缩量天数": (it.get("metrics") or {}).get("pullback_count"),
                "5日振幅%": (it.get("metrics") or {}).get("amp5"),
                "5日高点": (it.get("levels") or {}).get("hi5"),
            }
            for it in items[:30]
        ]
        st.dataframe(
            pd.DataFrame(rows),
            width="stretch",
            height=min(420, 40 + 35 * len(rows)),
            row_height=32,
            hide_index=True,
            column_config={
                "代码": st.column_config.TextColumn("代码", width="small"),
                "名称": st.column_config.TextColumn("名称", width="medium"),
                "蓄势分": st.column_config.NumberColumn("蓄势分", format="%.1f", width="small"),
                "MA5偏离%": st.column_config.NumberColumn("MA5偏离%", format="%.1f", width="small"),
                "5日位置%": st.column_config.NumberColumn("5日位置%", format="%.0f", width="small"),
                "缩量天数": st.column_config.NumberColumn("缩量天数", format="%d", width="small"),
                "5日振幅%": st.column_config.NumberColumn("5日振幅%", format="%.1f", width="small"),
                "5日高点": st.column_config.NumberColumn("5日高点", format="%.2f", width="small"),
            },
        )
        st.caption(
            "盘中 09:30–10:30：量比 ≥ 阈值、现价/均价 +0.5%~+1.5%、"
            "涨幅过 1.2×5日振幅 → 启动观察；主力净流出或大盘 risk_off 直接拦截。"
        )
    else:
        st.caption("当前没有入池标的。盘前会自动构建，也可以手动重建。")

    cfg = _load_monitor_config()
    bots = cfg.get("bots", {}) if isinstance(cfg.get("bots"), dict) else {}
    bot = str(cfg.get("active_bot") or "")
    bot_cfg = dict(bots.get(bot) or {}) if isinstance(bots.get(bot), dict) else {}
    bot_cfg["bot_kind"] = bot or bot_cfg.get("bot_kind", "")
    if st.button("立即重建观察池", width="stretch", key="coil_rebuild"):
        _ensure_coil_pool(bot_cfg, force=True)
        st.success("已开始后台构建，稍后刷新即可看到结果。")


def _render_monitor_panel() -> None:
    st.markdown("**🚀 监控启动**")
    try:
        _hb_path = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
        if _hb_path.exists():
            _hb = json.loads(_hb_path.read_text(encoding="utf-8"))
            _age = time.time() - float(_hb.get("ts") or 0)
            _phase = _hb.get("phase") or ""
            if _age < 7200 or _phase not in ("交易中", ""):
                st.success(
                    f"监控进程在线 · 阶段 {_phase} · 最后心跳 {_hb.get('time')}"
                )
            else:
                st.warning(f"心跳已过期（{_age/3600:.0f} 小时前），进程可能已退出")
    except Exception:  # noqa: BLE001
        pass
    _render_monitor_start()
    st.divider()
    st.markdown("**⚙️ 监控设置**")
    _render_monitor_settings()
    _render_coil_pool_panel()


def _render_monitor_settings() -> None:
    cfg = _load_monitor_config()
    bots = cfg.get("bots", {}) if isinstance(cfg.get("bots"), dict) else {}
    bot_options = ["飞书", "钉钉", "企业微信", "自定义 Webhook"]
    bot = st.selectbox("机器人类型", bot_options, key="monitor_bot_kind")
    saved_bot = bots.get(bot, {}) if isinstance(bots.get(bot), dict) else {}

    if st.session_state.get("_monitor_settings_bot") != bot:
        st.session_state["monitor_webhook"] = (
            str(saved_bot.get("webhook", "") or "")
            if _is_valid_webhook(saved_bot.get("webhook"))
            else ""
        )
        st.session_state["monitor_bot_secret"] = str(saved_bot.get("bot_secret", "") or "")
        st.session_state["monitor_interval"] = (
            int(saved_bot.get("interval", 1))
            if int(saved_bot.get("interval", 1) or 1) in (1, 5, 15)
            else 1
        )
        st.session_state["monitor_watch_mode"] = (
            saved_bot.get("watch_mode", "我的持仓")
            if str(saved_bot.get("watch_mode") or "").startswith(("我的持仓", "自定义代码", "全市场精选"))
            else "我的持仓"
        )
        st.session_state["monitor_custom_codes"] = str(saved_bot.get("custom_codes", "") or "")
        st.session_state["monitor_price_text"] = str(saved_bot.get("price_text", "") or "")
        st.session_state["monitor_signal_enabled"] = bool(saved_bot.get("signal_enabled", False))
        st.session_state["monitor_exclude_gem"] = bool(saved_bot.get("exclude_gem", True))
        st.session_state["monitor_ignition_enabled"] = bool(
            saved_bot.get("ignition_enabled", True)
        )
        st.session_state["monitor_entry_vr"] = float(
            saved_bot.get("entry_vr", 1.5) or 1.5
        )
        st.session_state["monitor_entry_atr_mult"] = float(
            saved_bot.get("entry_atr_mult", 1.2) or 1.2
        )
        st.session_state["monitor_entry_l1_max"] = float(
            saved_bot.get("entry_l1_max", 3.8) or 3.8
        )
        st.session_state["monitor_entry_l2_chg"] = float(
            saved_bot.get("entry_l2_chg", 6.0) or 6.0
        )
        st.session_state["monitor_entry_ma5_min"] = float(
            saved_bot.get("entry_ma5_dev_min", -1.0)
        )
        st.session_state["monitor_entry_ma5_max"] = float(
            saved_bot.get("entry_ma5_dev_max", 2.0)
        )
        st.session_state["monitor_entry_pos5_min"] = float(
            saved_bot.get("entry_pos5_min", 20.0)
        )
        st.session_state["monitor_entry_pos5_max"] = float(
            saved_bot.get("entry_pos5_max", 45.0)
        )
        st.session_state["_monitor_settings_bot"] = bot

    if saved_bot:
        st.caption(
            "该机器人已保存 · "
            + ("已测试通过" if saved_bot.get("tested") else "未通过测试，请先测试")
        )
    else:
        st.caption("该机器人尚未配置。")
    st.caption("保存配置后需测试发送；测试成功才会出现在「启动」页。")

    webhook = st.text_input(
        "Webhook URL",
        type="password",
        key="monitor_webhook",
        help="飞书/钉钉/企业微信的机器人 Webhook。",
    )
    bot_secret = st.text_input(
        "签名密钥（飞书/钉钉可选）",
        type="password",
        key="monitor_bot_secret",
        help="飞书机器人开启「签名校验」时填写；钉钉机器人使用「加签」时填写。",
    )
    interval = st.selectbox("检查间隔（分钟）", [1, 5, 15], key="monitor_interval")
    watch_mode = st.radio(
        "监控范围",
        ["我的持仓", "自定义代码", "全市场精选（沪深，不含科创）"],
        key="monitor_watch_mode",
        help="全市场精选会扫描沪深 A 股（剔除科创板 688/689 与北交所），按涨幅/量能/成交额初筛后跑技术面信号，推送选股原因与建议仓位。",
    )
    custom = ""
    if watch_mode.startswith("全市场精选"):
        holdings, _ = load_portfolio()
        codes = [
            _clean_stock_code(c)
            for c in holdings["代码"].tolist()
            if _clean_stock_code(c)
        ]
        st.caption(f"持仓 {len(codes)} 只继续做涨跌/买卖点提醒；盘前建五日蓄势池做起爆早报；另每 15 分钟扫描全市场推送精选")
    elif watch_mode == "我的持仓":
        holdings, _ = load_portfolio()
        codes = [
            _clean_stock_code(c)
            for c in holdings["代码"].tolist()
            if _clean_stock_code(c)
        ]
        st.caption(f"共 {len(codes)} 只持仓（实时读取持仓文件，新增持仓自动纳入监控）")
    else:
        custom = st.text_input(
            "代码（逗号分隔）",
            key="monitor_custom_codes",
            placeholder="600519, 002384",
        )
        codes = [c for c in (_clean_stock_code(x) for x in re.split(r"[,，\s]+", custom)) if c]

    st.caption(
        "预警分两级：一级 +2.5%~+3.8% 启动观察（涨幅还要过 1.2×5日振幅），"
        "二级 ≥+6% 或上影回吐过大 → 过热禁追；上涨提醒不再用旧的单一日阈值"
    )
    price_text = st.text_area(
        "价格提醒（可选，每行：代码,上限,下限）",
        key="monitor_price_text",
        placeholder="002384,110,80\n600519,1500,1400",
    )
    price_alerts = _parse_price_alerts(price_text)
    exclude_gem = st.checkbox(
        "选股排除创业板（300/301）",
        key="monitor_exclude_gem",
        help="默认开启：全市场推荐不会推送创业板股票；持仓/自选的提醒不受影响。",
    )
    signal_enabled = st.checkbox(
        "同时监控本地买卖点",
        key="monitor_signal_enabled",
        help="日线 MA/MACD/RSI/量能 + 分时 MACDFS/量比/大单资金/成交对比综合评分，出现强买点/卖点时推送。",
    )
    ignition_enabled = st.checkbox(
        "盘前蓄势池 + 盘中起爆（推荐）",
        key="monitor_ignition_enabled",
        help="盘前用五日位置（MA5 附近、5 日中低位、缩量回调、非空头排列）建观察池；"
             "盘中 09:30–10:30 量比≥1.5、现价/均价 +0.5%~+1.5%、涨幅过 1.2×5日振幅时触发启动观察，"
             "主力净流出或大盘 risk_off 直接拦截。定时汇总模式下不触发。",
    )
    with st.expander("起爆参数（高级，默认即可）", expanded=False):
        entry_vr = st.number_input(
            "量比门槛",
            min_value=1.0, max_value=3.0, step=0.1,
            key="monitor_entry_vr",
            help="09:30–10:30 实时量比达到该值才视为启动。默认 1.5。",
        )
        entry_atr_mult = st.number_input(
            "动态阈值倍数（×近5日振幅）",
            min_value=0.8, max_value=3.0, step=0.1,
            key="monitor_entry_atr_mult",
            help="当日涨幅 > 该倍数 × 近5日平均振幅 才触发。低波动票会自动提前。",
        )
        c1, c2 = st.columns(2)
        entry_l1_max = c1.number_input(
            "一级预警上限 %", min_value=2.0, max_value=6.0, step=0.1,
            key="monitor_entry_l1_max",
        )
        entry_l2_chg = c2.number_input(
            "二级过热阈值 %", min_value=4.0, max_value=10.0, step=0.1,
            key="monitor_entry_l2_chg",
        )
        c3, c4 = st.columns(2)
        entry_ma5_min = c3.number_input(
            "MA5偏离下限 %", min_value=-5.0, max_value=0.0, step=0.1,
            key="monitor_entry_ma5_min",
        )
        entry_ma5_max = c4.number_input(
            "MA5偏离上限 %", min_value=0.0, max_value=5.0, step=0.1,
            key="monitor_entry_ma5_max",
        )
        c5, c6 = st.columns(2)
        entry_pos5_min = c5.number_input(
            "5日位置下限 %", min_value=0.0, max_value=50.0, step=1.0,
            key="monitor_entry_pos5_min",
        )
        entry_pos5_max = c6.number_input(
            "5日位置上限 %", min_value=30.0, max_value=90.0, step=1.0,
            key="monitor_entry_pos5_max",
        )

    def _build_config(tested: bool) -> Dict[str, Any]:
        return {
            "bot_kind": bot,
            "webhook": _normalize_webhook(webhook),
            "bot_secret": str(bot_secret or "").strip(),
            "interval": int(interval),
            "watch_mode": watch_mode,
            "codes": codes if watch_mode == "自定义代码" else [],
            "custom_codes": custom if watch_mode == "自定义代码" else "",

            "price_text": price_text,
            "price_alerts": price_alerts,
            "signal_enabled": bool(signal_enabled),
            "exclude_gem": bool(exclude_gem),
            "ignition_enabled": bool(ignition_enabled),
            "entry_vr": float(entry_vr),
            "entry_atr_mult": float(entry_atr_mult),
            "entry_l1_max": float(entry_l1_max),
            "entry_l2_chg": float(entry_l2_chg),
            "entry_ma5_dev_min": float(entry_ma5_min),
            "entry_ma5_dev_max": float(entry_ma5_max),
            "entry_pos5_min": float(entry_pos5_min),
            "entry_pos5_max": float(entry_pos5_max),
            "tested": tested,
        }

    if st.button("保存设置", width="stretch", key="monitor_save"):
        cfg.setdefault("bots", {})
        cfg["bots"][bot] = _build_config(False)
        _save_monitor_config(cfg)
        st.success("已保存，请点「测试发送」。")

    if st.button("测试发送", width="stretch", key="monitor_test"):
        hook = _normalize_webhook(webhook)
        if not hook:
            st.error("请先填写 Webhook URL（当前为空）。")
        else:
            try:
                _send_bot_message(
                    bot,
                    hook,
                    "【STS】测试消息：机器人连接正常",
                    bot_secret,
                )
                cfg.setdefault("bots", {})
                cfg["bots"][bot] = _build_config(True)
                _save_monitor_config(cfg)
                st.success("测试消息已发送，配置已保存并通过测试。")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error("测试失败：" + _human_error(exc))


def _render_monitor_start() -> None:
    st.markdown("**🚀 监控启动**")
    try:
        _hb_path = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
        if _hb_path.exists():
            _hb = json.loads(_hb_path.read_text(encoding="utf-8"))
            _age = time.time() - float(_hb.get("ts") or 0)
            _phase = _hb.get("phase") or ""
            if _age < 7200 or _phase not in ("交易中", ""):
                st.success(
                    f"监控进程在线 · 阶段 {_phase} · 最后心跳 {_hb.get('time')}"
                )
            else:
                st.warning(f"心跳已过期（{_age/3600:.0f} 小时前），进程可能已退出")
    except Exception:  # noqa: BLE001
        pass
    cfg = _load_monitor_config()
    bots = cfg.get("bots", {}) if isinstance(cfg.get("bots"), dict) else {}
    tested = {
        bot: value
        for bot, value in bots.items()
        if isinstance(value, dict)
        and value.get("tested")
        and _is_valid_webhook(value.get("webhook"))
    }
    state = _monitor_state()
    with state.lock:
        running = bool(state.running)
        active_bot = str(state.active_bot or "")
        last_check = state.last_check
        phase = str(state.phase or "")

    if running and phase == "交易中":
        status_text = f"🟢 运行中 · {active_bot}"
    elif running:
        status_text = f"⏳ 已排程（{phase or '非交易时段'}，开市后自动启动）· {active_bot}"
    else:
        status_text = "⚪ 已手动停止"
    st.caption(
        f"状态：{status_text} · 时段：{phase or '—'} · 最近检查：{last_check or '—'}"
    )
    st.caption("休市时启动会进入「已排程」，开市后自动启动；手动暂停需重新启动。")

    if not tested:
        st.info("还没有测试通过的机器人配置，请先在「设置」里保存并测试发送。")
        return

    for bot, bot_cfg in tested.items():
        st.markdown(f"**{bot}**")
        st.caption(
            f"每 {bot_cfg.get('interval', 1)} 分钟 · "
            "两级预警 + 起爆拦截 · "
            f"{bot_cfg.get('watch_mode') or '我的持仓'}"
        )
        is_active = running and active_bot == bot
        start_label = "已排程" if (is_active and phase != "交易中") else "启动"
        _hb_alive = False
        try:
            _hb_p = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
            if _hb_p.exists():
                _hb_d = json.loads(_hb_p.read_text(encoding="utf-8"))
                _hb_alive = (time.time() - float(_hb_d.get("ts") or 0)) < 7200
        except Exception:  # noqa: BLE001
            _hb_alive = False
        if active_bot == bot and not running and not _hb_alive:
            st.warning(
                "⚠️ 该机器人已配置但**未在运行**（STS 重启后线程会停止）。"
                "点「启动」恢复；启动后会记住状态，下次打开自动恢复。"
            )
        cols = st.columns(2)
        if cols[0].button(
            start_label,
            width="stretch",
            key=f"monitor_start_{bot}",
            disabled=is_active,
        ):
            if running:
                _stop_monitor()
            _start_monitor({**bot_cfg, "bot_kind": bot})
            cfg["active_bot"] = bot
            cfg["auto_start"] = True
            _save_monitor_config(cfg)
            st.rerun()
        if cols[1].button(
            "暂停",
            width="stretch",
            key=f"monitor_pause_{bot}",
            disabled=not is_active,
        ):
            _stop_monitor()
            cfg["active_bot"] = ""
            cfg["auto_start"] = False
            _save_monitor_config(cfg)
            st.rerun()

    with st.expander("最近提醒"):
        alerts = list(state.alerts)
        if not alerts:
            st.caption("暂无")
        for item in reversed(alerts[-10:]):
            st.text(f"{item['time']} {item['message'].replace(chr(10), ' | ')}")


def render_portfolio_page(cfg: Dict[str, Any]) -> None:
    if st.button("← 返回看盘", key="portfolio_back_btn"):
        st.session_state["page_mode"] = ""
        st.rerun()
    st.subheader("💼 交易 · 持仓与组合分析")
    all_df, meta = load_portfolio()
    watch_count = int(all_df["自选"].fillna(False).sum()) if "自选" in all_df.columns else 0
    df = all_df[~all_df["自选"].fillna(False)].copy() if "自选" in all_df.columns else all_df
    if df.empty:
        st.info("当前没有持仓。请在左侧「持仓导入 / 修改」中添加，或到「自选」查看已清仓标的。")
        return

    st.caption(f"当前持仓 {len(df)} 只 · 自选 {watch_count} 只（自选不计入组合统计）")

    # 用实时快照刷新现价/市值/浮盈，避免展示 11/16 的旧快照
    chg_map: Dict[str, float] = {}
    for idx_row, row in df.iterrows():
        code = str(row.get("代码") or "").strip()
        if not code:
            continue
        try:
            quote = _fetch_quote(code)
        except Exception:  # noqa: BLE001
            continue
        if not quote.get("ok"):
            continue
        data = quote.get("data") or {}
        price = _positive_float(data.get("最新"))
        qty = _safe_float(row.get("持仓数量")) or 0.0
        if price:
            df.at[idx_row, "现价"] = price
            df.at[idx_row, "市值"] = price * qty
            cost = _safe_float(row.get("成本价")) or 0.0
            df.at[idx_row, "浮动盈亏"] = (price - cost) * qty
            df.at[idx_row, "盈亏比例"] = ((price / cost - 1) * 100) if cost else 0.0
        chg = _safe_float(data.get("涨幅"))
        if chg is not None:
            chg_map[code] = chg

    summary = portfolio_summary(df, meta)
    if chg_map:
        day_pnl = 0.0
        for _, row in df.iterrows():
            code = str(row.get("代码") or "").strip()
            chg = chg_map.get(code)
            mv = _safe_float(row.get("市值")) or 0.0
            if chg is None or not mv or (100 + chg) == 0:
                continue
            day_pnl += mv * chg / 100.0 / (1 + chg / 100.0)
        summary["day_pnl"] = day_pnl
        prev_value = summary["market_value"] - day_pnl
        summary["day_pnl_pct"] = day_pnl / prev_value * 100 if prev_value else None
    st.caption(
        f"数据快照：{summary['as_of']} · 来源：{summary['source']} · "
        "仅保存在本机 sts/data 目录"
    )
    st.info(
        "隐私说明：持仓文件不会上传到服务器；AI 组合诊断只发送权重、盈亏比例和技术指标，"
        "不发送账号、姓名、持仓数量和绝对金额。"
    )

    cards = [
        _metric_card(
            "总资产",
            f"¥{_fmt_price(summary['total_assets'])}",
            f"市值 ¥{_fmt_price(summary['market_value'])} · 可用 ¥{_fmt_price(summary['cash'])}",
        ),
        _metric_card(
            "浮动盈亏",
            f"¥{_fmt_price(summary['floating_pnl'])}",
            f"{_fmt_pct(summary['floating_pnl_pct'])} · 成本 ¥{_fmt_price(summary['cost_value'])}",
            _tone(summary["floating_pnl"]),
        ),
        _metric_card(
            "当日盈亏",
            f"¥{_fmt_price(summary['day_pnl'])}",
            _fmt_pct(summary["day_pnl_pct"]),
            _tone(summary["day_pnl"]),
        ),
        _metric_card(
            "仓位",
            _fmt_pct(summary["position_ratio"], signed=False),
            f"其他/逆回购 ¥{_fmt_price(summary['other_assets'])}",
        ),
        _metric_card(
            "前三大集中度",
            f"{summary['top3']:.1f}%",
            f"第一大 {summary['top1']:.1f}% · HHI {summary['hhi']:.3f}",
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)

    if sig2 is not None:
        try:
            reg = sig2.index_regime()
            state_txt = {
                "risk_on": "🟢 偏强",
                "neutral": "🟡 震荡",
                "risk_off": "🔴 走弱",
                "unknown": "⚪ 未知",
            }.get(str(reg.get("state")), "⚪ 未知")
            breadth = sig2.fetch_breadth()
            b_txt = (
                f" · 涨 {breadth['up']}/跌 {breadth['down']}，涨停 {breadth['limit_up']}/跌停 {breadth['limit_down']}"
                if breadth else ""
            )
            st.caption(
                f"市场状态：{state_txt} · 上证 {reg.get('close') or 0:.2f} / MA20 {reg.get('ma20') or 0:.2f}"
                f" · {reg.get('note') or ''}{b_txt}（{reg.get('as_of') or '—'}）"
            )
        except Exception:  # noqa: BLE001
            pass

    if summary["top3"] >= 70:
        st.warning(
            f"前三大持仓合计占股票市值 {summary['top3']:.1f}%，集中度较高；"
            "组合波动可能主要由少数重仓股驱动。"
        )
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = summary["sector_pct"].index[0]
        if summary["sector_pct"].iloc[0] >= 50:
            st.warning(
                f"「{top_sector}」板块占股票市值 {summary['sector_pct'].iloc[0]:.1f}%，"
                "存在明显的行业/主题集中风险。"
            )

    codes_for_scan = tuple(code for code in df["代码"].tolist() if code)
    scans = []
    if codes_for_scan:
        with st.spinner("正在扫描持仓技术指标…"):
            scans = _scan_holdings(codes_for_scan)
    change_map = {
        s.get("代码"): s.get("今日涨跌")
        for s in scans
        if not s.get("错误") and s.get("代码")
    }

    today_trades = load_trade_log()
    today_ops: List[Dict[str, Any]] = []
    if not today_trades.empty:
        today_trades = today_trades[
            today_trades["日期"].dt.normalize() == pd.Timestamp.now().normalize()
        ]
    if not today_trades.empty:
        sold_codes = tuple(dict.fromkeys(today_trades["代码"].tolist()))
        with st.spinner("正在复盘今日卖出标的…"):
            sold_scans = {s.get("代码"): s for s in _scan_holdings(sold_codes)}
        for _, trade in today_trades.iterrows():
            code = str(trade["代码"])
            scan = sold_scans.get(code, {})
            current = _safe_float(scan.get("最新价"))
            sell_price = _safe_float(trade["价格"])
            after_pct = (
                (current / sell_price - 1) * 100
                if current is not None and sell_price
                else None
            )
            today_ops.append({
                "date": trade["日期"].date(),
                "code": code,
                "name": str(trade["名称"]),
                "side": str(trade["方向"]),
                "price": sell_price,
                "qty": _safe_float(trade["数量"]),
                "amount": _safe_float(trade["金额"]),
                "pnl": _safe_float(trade["实现盈亏"]),
                "current": current,
                "change": _safe_float(scan.get("今日涨跌")),
                "after_pct": after_pct,
                "signal": str(scan.get("技术信号") or ""),
            })

        st.markdown("**📌 今日操作**")
        st.dataframe(
            pd.DataFrame([
                {
                    "日期": op["date"],
                    "名称": op["name"],
                    "代码": op["code"],
                    "方向": op["side"],
                    "成交价": op["price"],
                    "数量": op["qty"],
                    "金额": op["amount"],
                    "实现盈亏": op["pnl"],
                    "现价": op["current"],
                    "卖后涨跌%": op["after_pct"],
                    "技术信号": op["signal"],
                }
                for op in today_ops
            ]),
            width="stretch",
            hide_index=True,
            column_config={
                "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD"),
                "成交价": st.column_config.NumberColumn("成交价", format="%.3f"),
                "数量": st.column_config.NumberColumn("数量", format="%.0f"),
                "金额": st.column_config.NumberColumn("金额", format="%.2f"),
                "实现盈亏": st.column_config.NumberColumn("实现盈亏", format="%.2f"),
                "现价": st.column_config.NumberColumn("现价", format="%.3f"),
                "卖后涨跌%": st.column_config.NumberColumn("卖后涨跌%", format="%.2f"),
            },
        )
        total_pnl = sum(op["pnl"] or 0.0 for op in today_ops)
        st.caption(
            f"今日 {len(today_ops)} 笔卖出，实现盈亏 {total_pnl:+,.2f}；"
            "AI 诊断会据此判断是否具备买回条件。"
        )

    def _fmt_amt(value: Any, signed: bool = False) -> str:
        f = _safe_float(value)
        if f is None:
            return "—"
        return f"{f:+,.2f}" if signed else f"{f:,.2f}"

    rows_html: List[str] = []
    for i, row in df.iterrows():
        code = str(row["代码"]).strip()
        name = html.escape(str(row["名称"]))
        mv = _safe_float(row["市值"])
        pnl = _safe_float(row["浮动盈亏"])
        pnl_pct = _safe_float(row["盈亏比例"])
        qty = _safe_float(row["持仓数量"])
        avail = _safe_float(row["可用数量"])
        cost = _safe_float(row["成本价"])
        price = _safe_float(row["现价"])
        weight = float(summary["weights"].get(i, 0.0))
        sector = html.escape(str(row["板块"]))
        chg = _safe_float(change_map.get(code))
        today_pnl = None
        if chg is not None and mv and (100.0 + chg) != 0:
            today_pnl = mv * (chg / 100.0) / (1.0 + chg / 100.0)
        pnl_cls = "up" if (pnl is not None and pnl >= 0) else ("down" if pnl is not None else "")
        today_cls = "up" if (chg is not None and chg >= 0) else ("down" if chg is not None else "")
        name_inner = (
            f'<div class="n">{name}</div><div class="s">{html.escape(code)}</div>'
        )
        if code:
            name_cell = (
                f'<a class="stock-link" href="?view={html.escape(code)}" target="_self">'
                f"{name_inner}</a>"
            )
        else:
            name_cell = name_inner
        rows_html.append(
            "<tr>"
            f'<td class="name">{name_cell}</td>'
            f'<td class="num"><div class="v">{_fmt_amt(mv)}</div><div class="s">市值</div></td>'
            f'<td class="num {pnl_cls}"><div class="v">{_fmt_amt(pnl, signed=True)}</div>'
            f'<div class="s">{_fmt_pct(pnl_pct)}</div></td>'
            f'<td class="num"><div class="v">{_fmt_price(qty, 0)}</div><div class="s">{_fmt_price(avail, 0)}</div></td>'
            f'<td class="num"><div class="v">{_fmt_price(cost)}</div><div class="s">{_fmt_price(price)}</div></td>'
            f'<td class="num {today_cls}"><div class="v">{_fmt_amt(today_pnl, signed=True)}</div>'
            f'<div class="s">{_fmt_pct(chg)}</div></td>'
            f'<td class="num"><div class="v">{weight:.2f}%</div><div class="s">{sector}</div></td>'
            "</tr>"
        )
    table_html = (
        '<div class="holdings-wrap"><table class="holdings-app"><thead><tr>'
        "<th>名称 / 代码</th><th>市值</th><th>盈亏 / 盈亏%</th>"
        "<th>持仓 / 可用</th><th>成本 / 现价</th><th>当日盈亏 / %</th><th>仓位 / 板块</th>"
        "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table></div>"
    )
    st.markdown(table_html, unsafe_allow_html=True)
    st.caption("💡 涨红跌绿；点击名称/代码进入单股看盘。")

    if scans:
        st.markdown("**技术指标明细**")

        def _fmt_ind(value: Any, digits: int) -> str:
            f = _safe_float(value)
            return f"{f:.{digits}f}" if f is not None else "—"

        def _reading(row: pd.Series) -> str:
            price = _safe_float(row.get("最新价"))
            ma5 = _safe_float(row.get("MA5"))
            ma20 = _safe_float(row.get("MA20"))
            macd = _safe_float(row.get("MACD"))
            rsi = _safe_float(row.get("RSI14"))
            parts: List[str] = []
            if price is not None and ma5 is not None:
                parts.append("价在MA5" + ("上" if price >= ma5 else "下"))
            if price is not None and ma20 is not None:
                parts.append("MA20" + ("上" if price >= ma20 else "下"))
            if macd is not None:
                parts.append("MACD" + ("多头" if macd > 0 else "空头"))
            if rsi is not None:
                if rsi >= 70:
                    parts.append("RSI超买")
                elif rsi <= 30:
                    parts.append("RSI超卖")
                else:
                    parts.append("RSI中性")
            return "；".join(parts) if parts else "—"

        def _advice(row: pd.Series) -> str:
            sig = evaluate_trade_signal(
                _safe_float(row.get("最新价")),
                _safe_float(row.get("MA5")),
                _safe_float(row.get("MA20")),
                None,
                None,
                _safe_float(row.get("MACD")),
                _safe_float(row.get("RSI14")),
                _safe_float(row.get("今日涨跌")),
            )
            return sig["signal"]

        scan_df = pd.DataFrame(scans)
        view = pd.DataFrame({
            "名称": scan_df["名称"].astype(str),
            "MA5": scan_df["MA5"].map(lambda v: _fmt_ind(v, 2)),
            "MA20": scan_df["MA20"].map(lambda v: _fmt_ind(v, 2)),
            "MACD": scan_df["MACD"].map(lambda v: _fmt_ind(v, 3)),
            "RSI14": scan_df["RSI14"].map(lambda v: _fmt_ind(v, 1)),
            "解读": scan_df.apply(_reading, axis=1),
            "本地信号": scan_df.get("本地信号", scan_df.apply(_advice, axis=1)),
            "建议仓位": scan_df.get("建议仓位", 0.0).map(lambda v: f"{float(v or 0) * 100:.1f}%"),
            "买入止损": scan_df.get("止损", pd.Series([None] * len(scan_df))).map(
                lambda v: _fmt_ind(v, 3)
            ),
            "防守止损": scan_df.get("防守止损", pd.Series([None] * len(scan_df))).map(
                lambda v: _fmt_ind(v, 3)
            ),
            "距防守位": scan_df.get("距止损%", pd.Series([None] * len(scan_df))).map(
                lambda v: f"-{v:.1f}%" if pd.notna(v) else "—"
            ),
        })
        st.dataframe(
            view,
            width="stretch",
            hide_index=True,
            column_config={
                "名称": st.column_config.TextColumn("名称", width="small"),
                "MA5": st.column_config.TextColumn("MA5", width="small"),
                "MA20": st.column_config.TextColumn("MA20", width="small"),
                "MACD": st.column_config.TextColumn("MACD", width="small"),
                "RSI14": st.column_config.TextColumn("RSI14", width="small"),
                "解读": st.column_config.TextColumn("解读", width="large"),
                "本地信号": st.column_config.TextColumn("本地信号", width="small"),
                "建议仓位": st.column_config.TextColumn("建议仓位", width="small"),
                "买入止损": st.column_config.TextColumn("买入止损", width="small"),
                "防守止损": st.column_config.TextColumn("防守止损", width="small"),
                "距防守位": st.column_config.TextColumn("距防守位", width="small"),
            },
        )
        market_reasons: set = set()
        stock_lines: List[str] = []
        only_market: List[str] = []
        for s in scans:
            if not s.get("否决"):
                continue
            reasons = [x.strip() for x in str(s["否决"]).split("；") if x.strip()]
            specific = [x for x in reasons if not any(k in x for k in ("市场", "中长期"))]
            for x in reasons:
                if any(k in x for k in ("市场", "中长期")):
                    market_reasons.add(x)
            if specific:
                stock_lines.append(f"- **{s['名称']}（{s['代码']}）**：" + "；".join(specific))
            else:
                only_market.append(f"{s['名称']}（{s['代码']}）")
        if market_reasons or stock_lines or only_market:
            lines_ = [f"- 市场层面：{m}" for m in sorted(market_reasons)]
            lines_ += stock_lines
            if only_market:
                lines_.append(f"- 仅受市场限制：{'、'.join(only_market)}")
            st.warning("⛔ 熔断/否决：\n\n" + "\n".join(lines_))
        st.caption(
            "⚠️ 本地信号 = 原规则 + 市场状态 / 跌停熔断 / 公告事件 / 相对强度门控；仅供参考。"
        )
        failed = [s for s in scans if s.get("错误")]
        for s in failed:
            st.text(f"{s['名称']}（{s['代码']}）：{s['错误']}")

    total_mv = float(df["市值"].fillna(0).sum())
    sector_rows = []
    for sector_name, group in df.groupby("板块"):
        mv = float(group["市值"].fillna(0).sum())
        valid = group.copy()
        valid["_chg"] = valid["代码"].map(change_map)
        valid = valid.dropna(subset=["_chg"])
        weights = valid["市值"].fillna(0)
        chg = (
            float((valid["_chg"] * weights).sum() / weights.sum())
            if weights.sum() > 0
            else None
        )
        sector_rows.append({
            "板块": sector_name,
            "权重(%)": mv / total_mv * 100 if total_mv else 0.0,
            "今日涨跌(%)": chg,
        })
    sector_change = pd.DataFrame(sector_rows).sort_values("权重(%)", ascending=False)

    sector = summary["sector_pct"].copy()
    if len(sector) > 1:
        small = sector[sector < 2]
        if len(small):
            sector = sector[sector >= 2]
            sector.loc["其他"] = float(small.sum())
    fig_sector = go.Figure(
        go.Pie(
            labels=list(sector.index),
            values=[float(v) for v in sector.values],
            hole=0.55,
            textinfo="label+percent",
            hovertemplate="%{label}：%{percent}<extra></extra>",
        )
    )
    fig_sector.update_layout(
        title="板块分布（占股票市值）",
        height=430,
        margin=dict(l=20, r=20, t=50, b=30),
        showlegend=False,
        plot_bgcolor="white",
        paper_bgcolor="white",
        template="plotly_white",
    )

    chart_cols = st.columns([1.1, 1])
    with chart_cols[0]:
        st.plotly_chart(fig_sector, width="stretch", config={"displaylogo": False})
    with chart_cols[1]:
        st.markdown("**板块整体涨跌**")
        st.caption("按持仓市值加权的当日涨跌")
        st.dataframe(
            sector_change,
            width="stretch",
            hide_index=True,
            column_config={
                "板块": st.column_config.TextColumn("板块", width="medium"),
                "权重(%)": st.column_config.NumberColumn(
                    "权重(%)", format="%.2f", width="small"
                ),
                "今日涨跌(%)": st.column_config.NumberColumn(
                    "今日涨跌(%)", format="%.2f", width="small"
                ),
            },
        )

    st.divider()
    st.subheader("🤖 AI 组合诊断")
    st.caption("只发送持仓权重、盈亏比例、板块分布和技术指标；不发送账号、姓名、数量和绝对金额。")
    if cfg["engine_choice"] == "仅本地规则":
        st.caption("当前为「仅本地规则」模式。")
    elif cfg["api_key"]:
        st.caption(f"当前将调用大模型：{cfg['model']}。")
    else:
        st.caption("未配置 API Key，将使用本地规则引擎。")

    analyze = st.button("让 AI 诊断组合", type="primary", key="portfolio_analyze")
    if analyze:
        context = build_portfolio_context(df, summary, scans, today_ops)
        prompt = (
            "请基于以下持仓组合数据，输出一份组合结构与风险诊断报告，包含：\n"
            "## 一、组合结构\n## 二、集中度与风格暴露\n## 三、盈亏结构\n"
            "## 四、持仓技术面\n## 五、今日操作复盘与是否买回\n"
            "## 六、风险清单与观察点\n\n"
            "不要编造数据，不要给出确定性买卖指令，结尾注明不构成投资建议。\n\n"
            + context
        )
        use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
        notice = ""
        if use_llm:
            try:
                report = call_llm(
                    cfg["api_key"], cfg["base_url"], cfg["model"], prompt,
                    system_prompt=PORTFOLIO_SYSTEM_PROMPT,
                )
                engine = f"大模型 · {cfg['model']}"
            except Exception as exc:  # noqa: BLE001
                report = local_portfolio_analysis(df, summary, scans, today_ops)
                engine = "本地规则引擎（降级）"
                notice = "大模型调用失败，已降级：" + _human_error(exc)
        else:
            report = local_portfolio_analysis(df, summary, scans, today_ops)
            engine = "本地规则引擎"
        st.session_state["portfolio_report"] = report
        st.session_state["portfolio_engine"] = engine
        st.session_state["portfolio_notice"] = notice
        st.session_state["portfolio_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st.session_state["portfolio_key"] = (
            f"{PORTFOLIO_CSV.stat().st_mtime if PORTFOLIO_CSV.exists() else 0}"
            f"|{cfg['engine_choice']}"
        )

    report_key = (
        f"{PORTFOLIO_CSV.stat().st_mtime if PORTFOLIO_CSV.exists() else 0}"
        f"|{cfg['engine_choice']}"
    )
    if st.session_state.get("portfolio_report") and st.session_state.get("portfolio_key") == report_key:
        st.markdown(
            f"**引擎**：{st.session_state['portfolio_engine']} · "
            f"**生成时间**：{st.session_state['portfolio_at']}"
        )
        if st.session_state.get("portfolio_notice"):
            st.warning(st.session_state["portfolio_notice"])
        st.markdown(st.session_state["portfolio_report"])
        st.download_button(
            "下载组合诊断报告",
            data=st.session_state["portfolio_report"],
            file_name=f"portfolio_{datetime.now().strftime('%Y%m%d')}_诊断.md",
            mime="text/markdown",
            key="portfolio_report_download",
        )
        st.caption("⚠️ 本报告由 AI/规则引擎自动生成，仅供学习研究，不构成任何投资建议。")
    elif st.session_state.get("portfolio_report"):
        st.info("持仓数据已更新，请重新点击「让 AI 诊断组合」。")



# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="📈", layout="wide",
                       initial_sidebar_state="expanded")
    inject_css()

    # 监控自动恢复：上次点过「启动」的机器人，进程重启后自动拉起
    try:
        _mcfg = _load_monitor_config()
        if _mcfg.get("auto_start") and _mcfg.get("active_bot"):
            _bot = str(_mcfg["active_bot"])
            _bot_cfg = (_mcfg.get("bots") or {}).get(_bot)
            _mstate = _monitor_state()
            if _bot_cfg and not _mstate.running:
                _start_monitor({**_bot_cfg, "bot_kind": _bot})
    except Exception:  # noqa: BLE001
        pass

    if "last_refresh_at" not in st.session_state:
        st.session_state["last_refresh_at"] = datetime.now().strftime("%H:%M:%S")
    head_left, head_right = st.columns([4.8, 2.8])
    with head_left:
        st.title("📈 " + APP_TITLE)
        st.caption(
            "Smarter Trade System · 本地看盘 · AI 技术面分析　|　"
            "A 股日线 · 实时快照 · Streamlit + AkShare + Plotly"
        )
    with head_right:
        st.markdown("<div style='height: 1.6rem;'></div>", unsafe_allow_html=True)
        btn_col, time_col = st.columns([1, 1.5])
        with btn_col:
            if st.button("🔄 刷新", width="stretch", key="top_refresh"):
                st.cache_data.clear()
                st.session_state["last_refresh_at"] = datetime.now().strftime("%H:%M:%S")
                st.rerun()
        with time_col:
            st.markdown(
                "<div style='display:flex;align-items:center;height:2.5rem;"
                "gap:6px;font-size:0.8rem;color:#6b7280;white-space:nowrap;'>"
                "刷新时间 <span style='color:#111827;font-weight:600;'>"
                f"{st.session_state['last_refresh_at']}</span></div>",
                unsafe_allow_html=True,
            )

    if not AKSHARE_AVAILABLE:
        st.error("缺少依赖 akshare，无法运行。")
        st.code("pip install -U akshare", language="bash")
        if AKSHARE_IMPORT_ERROR:
            with st.expander("导入错误详情"):
                st.text(AKSHARE_IMPORT_ERROR)
        st.stop()

    # 持仓表点击「名称/代码」→ 跳转到单股看盘
    view_raw = st.query_params.get("view")
    if isinstance(view_raw, list):
        view_raw = view_raw[0] if view_raw else None
    if view_raw:
        st.session_state["symbol_input"] = str(view_raw).strip()
        st.session_state["page_mode"] = ""
        st.session_state["bulk_view"] = ""
        st.session_state.pop("stock_searchbox", None)
        try:
            st.query_params.clear()
        except Exception:  # noqa: BLE001
            pass

    if "page_mode" not in st.session_state and "bulk_view" not in st.session_state:
        st.session_state["page_mode"] = "portfolio"
    if "bulk_view" not in st.session_state:
        st.session_state["bulk_view"] = "holdings"

    cfg = render_sidebar()

    auto_choice = str(st.session_state.get("auto_refresh_choice", "60秒"))
    auto_seconds = {"30秒": 30, "60秒": 60, "120秒": 120}.get(auto_choice, 0)
    if auto_seconds and _market_open_now():
        st_autorefresh(interval=auto_seconds * 1000, key="sts_auto_refresh")

    if st.session_state.get("page_mode") == "portfolio":
        render_portfolio_page(cfg)
        return

    if st.session_state.get("bulk_view") in ("holdings", "watchlist"):
        st.subheader("📊 批量看盘")
        render_bulk_charts(cfg["period"], cfg["lookback"], cfg["adjust"])
        st.caption("在左侧搜索框选择股票可进入单股看盘；点「收起批量看盘」返回单股。")
        return

    # 规范化并校验代码
    try:
        symbol = normalize_symbol(cfg["raw_symbol"])
    except ValueError as exc:
        st.error(str(exc))
        st.stop()

    # 拉取数据（含异常处理与降级）
    try:
        with st.spinner("正在获取行情与技术指标…"):
            metrics, df, warnings = load_market_data(
                symbol, _lookback_for_period(cfg["period"], cfg["lookback"]), cfg["adjust"]
            )
            metrics["margin"] = _fetch_margin_detail(symbol)
    except DataUnavailable as exc:
        st.error(str(exc))
        st.info("可尝试：检查网络、稍后重试，或点击右上角「刷新行情」。")
        st.stop()
    except Exception as exc:  # noqa: BLE001
        st.error("加载数据时发生未预期错误：" + _human_error(exc))
        with st.expander("错误详情"):
            st.exception(exc)
        st.stop()

    # 标题区
    st.markdown(
        f"### {html.escape(metrics['name'])}　"
        f"<span style='font-size:0.9rem;opacity:0.6;font-weight:400;'>{html.escape(symbol)} · "
        f"{html.escape(metrics['industry'])}</span>",
        unsafe_allow_html=True,
    )
    st.caption(
        f"行情日期 {metrics['data_date']} · 抓取 {metrics['quote_time']} · "
        f"来源 {metrics['data_source']} · 复权 {cfg['adjust_label']}"
    )

    if warnings:
        st.warning(" ".join(warnings))
    if metrics["debug_errors"]:
        with st.expander("数据源返回信息（仅调试用）"):
            for e in metrics["debug_errors"]:
                st.text("- " + e)

    # 指标卡 + 信号
    render_metrics(metrics)
    render_signals(build_signals(metrics))
    render_indicator_cards(metrics)
    render_trade_signal(metrics)

    st.divider()

    # 图表
    st.subheader(f"📊 {cfg['period']}图表")
    render_period_chart(symbol, metrics, df, cfg["period"], cfg["lookback"])

    with st.expander("查看最近 20 个交易日明细"):
        margin = metrics.get("margin")
        if margin:
            ratio_txt = ""
            try:
                import margin_data as _md

                cap = metrics.get("float_cap")
                info = _md.describe(symbol, (cap or 0) / 1e8 if cap else None,
                                    metrics.get("amount"))
                if info.get("available") and info.get("ratio") is not None:
                    ratio_txt = f"｜{info['label']}"
                    if info.get("free_ratio"):
                        ratio_txt += f"，自由流通比例 {info['free_ratio'] * 100:.0f}%"
            except Exception:  # noqa: BLE001
                ratio_txt = ""
            st.caption(
                f"融资融券 {margin.get('date', '')}："
                f"融资买入 {_fmt_amount(margin.get('buy'))}｜"
                f"融资余额 {_fmt_amount(margin.get('balance'))}｜"
                f"融券余额 {_fmt_amount(margin.get('short_balance'))}"
                f"{ratio_txt}"
            )
        show_df = df.tail(20).sort_values("日期", ascending=False)[
            ["日期", "开盘", "最高", "最低", "收盘", "涨跌幅", "成交量", "换手率", "MA5", "MA20", "DIF", "DEA", "MACD"]
        ].copy()
        st.dataframe(
            show_df,
            width="stretch",
            hide_index=True,
            column_config={
                "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD"),
                "成交量": st.column_config.NumberColumn("成交量(手)", format="%.0f"),
                "涨跌幅": st.column_config.NumberColumn("涨跌幅(%)", format="%.2f"),
                "换手率": st.column_config.NumberColumn("换手率(%)", format="%.2f"),
            },
        )

    st.divider()

    # AI 诊断
    st.subheader("🤖 AI 技术面诊断")
    st.caption("点击按钮，将当前标的的快照、技术指标与近 20 个交易日走势汇总后生成多维度分析报告。")

    if cfg["engine_choice"] == "仅本地规则":
        engine_hint = "当前为「仅本地规则」模式。"
    elif cfg["api_key"]:
        engine_hint = f"当前将调用大模型：{cfg['model']}。"
    else:
        engine_hint = "未配置 API Key，将使用本地规则引擎（可在侧边栏配置）。"
    st.caption("🔧 " + engine_hint)

    analyze_clicked = st.button("让 AI 诊断盘面", type="primary", key="analyze_button")

    report_key = f"{symbol}|{metrics['data_date']}|{cfg['engine_choice']}"

    if analyze_clicked:
        prompt = build_analysis_prompt(build_context(metrics, df))
        use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
        if use_llm:
            st.session_state["ai_job_id"] = _start_ai_job(
                cfg, prompt, local_analysis(metrics)
            )
            st.session_state["ai_job_started"] = time.time()
            st.session_state["ai_job_key"] = report_key
            st.session_state.pop("analysis_report", None)
        else:
            st.session_state["analysis_report"] = local_analysis(metrics)
            st.session_state["analysis_engine"] = "本地规则引擎"
            st.session_state["analysis_notice"] = ""
            st.session_state["analysis_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            st.session_state["analysis_elapsed"] = 0.0
            st.session_state["analysis_key"] = report_key

    # 后台任务：最多等待 15 秒
    job_id = st.session_state.get("ai_job_id")
    if job_id:
        started = st.session_state.get("ai_job_started", time.time())
        deadline = started + 15
        job = None
        with st.spinner("AI 正在分析…（最多等待 15 秒）"):
            while time.time() < deadline:
                with _AI_JOBS_LOCK:
                    job = _AI_JOBS.get(job_id)
                if job and job.get("status") == "done":
                    break
                time.sleep(0.4)
        with _AI_JOBS_LOCK:
            job = _AI_JOBS.get(job_id)
        if job and job.get("status") == "done":
            st.session_state["analysis_report"] = job["report"]
            st.session_state["analysis_engine"] = job["engine"]
            st.session_state["analysis_notice"] = job.get("notice", "")
            st.session_state["analysis_at"] = job.get(
                "finished_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )
            st.session_state["analysis_elapsed"] = job.get("elapsed", 0.0)
            st.session_state["analysis_key"] = st.session_state.get("ai_job_key", report_key)
            with _AI_JOBS_LOCK:
                _AI_JOBS.pop(job_id, None)
            for key in ("ai_job_id", "ai_job_started", "ai_job_key"):
                st.session_state.pop(key, None)
            job_id = None
        else:
            st.info("处理中… 报告生成后会显示。可点「刷新状态」查看。")
            if st.button("刷新状态", key="refresh_ai_status"):
                st.rerun()

    if st.session_state.get("analysis_report") and st.session_state.get("analysis_key") == report_key:
        elapsed = st.session_state.get("analysis_elapsed")
        meta_line = (
            f"**引擎**：{st.session_state['analysis_engine']} · "
            f"**生成时间**：{st.session_state['analysis_at']}"
        )
        if elapsed:
            meta_line += f" · 耗时 {elapsed:.1f}s"
        st.markdown(meta_line)
        if st.session_state.get("analysis_notice"):
            st.warning(st.session_state["analysis_notice"])
        st.markdown(st.session_state["analysis_report"])
        st.download_button(
            "下载 Markdown 报告",
            data=st.session_state["analysis_report"],
            file_name=f"{symbol}_{metrics['data_date']}_技术面分析.md",
            mime="text/markdown",
            key="download_report",
        )
        st.caption("⚠️ 本报告由 AI/规则引擎自动生成，仅供学习研究，不构成任何投资建议。")
    elif st.session_state.get("analysis_report"):
        st.info("行情已更新，请重新点击「让 AI 诊断盘面」生成最新报告。")


if __name__ == "__main__":
    main()
