"""场外基金数据：基本信息、最新净值、债券持仓（底层穿透）。

数据源：天天基金/东方财富（经 akshare）。基金债券持仓按季度披露，存在滞后；
股票/QDII 基金可能没有债券持仓，返回空表而不是报错。
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any, Dict, Optional

import pandas as pd
import streamlit as st

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False

from sts.core.common import _safe_float

FUND_TYPE = "场外基金"
_BOND_COLUMNS = ["债券代码", "债券名称", "占净值比例", "持仓市值", "季度"]
_STOCK_COLUMNS = ["股票代码", "股票名称", "占净值比例", "持股数", "持仓市值", "季度"]
_HOLDING_ALIASES = {
    "股票": {
        "股票代码": ("股票代码", "证券代码", "代码", "symbol", "code"),
        "股票名称": ("股票名称", "证券名称", "名称", "name"),
        "占净值比例": ("占净值比例", "净值占比", "weight"),
        "持股数": ("持股数", "持股数量", "shares"),
        "持仓市值": ("持仓市值", "市值", "market_value"),
        "季度": ("季度", "报告期", "quarter"),
    },
    "债券": {
        "债券代码": ("债券代码", "证券代码", "代码", "symbol", "code"),
        "债券名称": ("债券名称", "证券名称", "名称", "name"),
        "占净值比例": ("占净值比例", "净值占比", "weight"),
        "持仓市值": ("持仓市值", "市值", "market_value"),
        "季度": ("季度", "报告期", "quarter"),
    },
}


def normalize_holding_frame(frame: pd.DataFrame, kind: str = "股票") -> pd.DataFrame:
    """把不同数据源的持仓列统一成系统字段/类型（数据源适配层）。"""
    columns = _STOCK_COLUMNS if kind == "股票" else _BOND_COLUMNS
    aliases = _HOLDING_ALIASES.get(kind, _HOLDING_ALIASES["股票"])
    if frame is None:
        return pd.DataFrame(columns=columns)
    rename = {}
    for target, names in aliases.items():
        for name in names:
            if name in frame.columns:
                rename[name] = target
                break
    rows = frame.rename(columns=rename).copy()
    for col in columns:
        if col not in rows.columns:
            rows[col] = None
    rows = rows[columns]
    code_col = columns[0]
    rows[code_col] = rows[code_col].astype(str).str.strip()
    rows[code_col] = rows[code_col].map(lambda x: x.zfill(6) if x.isdigit() else x)
    rows[columns[1]] = rows[columns[1]].fillna("").astype(str).str.strip()
    for col in columns:
        if col not in (code_col, columns[1], "季度"):
            rows[col] = pd.to_numeric(rows[col], errors="coerce").astype(float)
    rows["季度"] = rows["季度"].fillna("").astype(str).str.strip()
    rows = rows[(rows[code_col] != "") & (rows[columns[1]] != "")]
    return rows.drop_duplicates(subset=[code_col, "季度"]).reset_index(drop=True)


def normalize_fund_code(raw: Any) -> str:
    text = str(raw or "").strip().replace(".0", "")
    return text.zfill(6) if text.isdigit() and len(text) <= 6 else ""


@st.cache_data(ttl=86400, show_spinner=False)
def fund_basic(code: str) -> Dict[str, Any]:
    """基金名称/类型/公司等基本信息；失败返回 error，不抛异常。"""
    code = normalize_fund_code(code)
    if not code or not AKSHARE_AVAILABLE:
        return {"code": code, "name": "", "type": "", "company": "", "error": "akshare 不可用"}
    try:
        frame = ak.fund_individual_basic_info_xq(symbol=code)
        data = {str(k).strip(): str(v).strip() for k, v in zip(frame["item"], frame["value"])}
        return {
            "code": code,
            "name": data.get("基金名称", ""),
            "type": data.get("基金类型", ""),
            "company": data.get("基金公司", ""),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "name": "", "type": "", "company": "", "error": str(exc)}


@st.cache_data(ttl=3600, show_spinner=False)
def fund_nav(code: str) -> Dict[str, Any]:
    """最新单位净值；失败返回 error。"""
    code = normalize_fund_code(code)
    if not code or not AKSHARE_AVAILABLE:
        return {"code": code, "nav": None, "date": "", "error": "akshare 不可用"}
    try:
        frame = ak.fund_open_fund_info_em(
            symbol=code, indicator="单位净值走势", period="1月"
        )
        frame = frame.dropna(subset=["净值日期", "单位净值"])
        last = frame.iloc[-1]
        return {
            "code": code,
            "nav": float(last["单位净值"]),
            "date": str(last["净值日期"])[:10],
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "nav": None, "date": "", "error": str(exc)}


@st.cache_data(ttl=86400, show_spinner=False)
def fund_bond_holdings(code: str, year: Optional[str] = None) -> Dict[str, Any]:
    """基金债券持仓；优先查指定年/今年，空则回退上一年。"""
    code = normalize_fund_code(code)
    if not code or not AKSHARE_AVAILABLE:
        return {"code": code, "rows": pd.DataFrame(columns=_BOND_COLUMNS), "year": "", "error": "akshare 不可用"}
    years = [str(year)] if year else [str(date.today().year), str(date.today().year - 1)]
    errors = []
    for y in years:
        try:
            frame = ak.fund_portfolio_bond_hold_em(symbol=code, date=y)
        except Exception as exc:  # noqa: BLE001
            # 股票/QDII 基金没有债券持仓表时，akshare 会抛 KeyError('占净值比例')；
            # 这是“无债券披露”，不是数据源故障。
            if "占净值比例" not in str(exc):
                errors.append(f"{y}: {exc}")
            continue
        if frame is None or frame.empty:
            continue
        rows = normalize_holding_frame(frame, "债券")
        if rows.empty:
            continue
        return {
            "code": code,
            "rows": rows,
            "year": y,
            "error": "",
            "quarter": latest_quarter(rows),
        }
    return {
        "code": code,
        "rows": pd.DataFrame(columns=_BOND_COLUMNS),
        "year": "",
        "error": "；".join(errors[-2:]) if errors else "没有披露债券持仓",
    }


@st.cache_data(ttl=3600, show_spinner=False)
def fund_nav_history(code: str) -> pd.DataFrame:
    """基金完整单位净值历史：日期 / 净值 / 日涨幅。"""
    code = normalize_fund_code(code)
    if not code or not AKSHARE_AVAILABLE:
        return pd.DataFrame(columns=["日期", "净值", "日涨幅"])
    try:
        frame = ak.fund_open_fund_info_em(
            symbol=code, indicator="单位净值走势", period="成立来"
        )
        frame = frame.rename(columns={"净值日期": "日期", "单位净值": "净值", "日增长率": "日涨幅"})
        frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
        for col in ("净值", "日涨幅"):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
        frame = frame.dropna(subset=["日期", "净值"]).sort_values("日期")
        return frame[["日期", "净值", "日涨幅"]].reset_index(drop=True)
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["日期", "净值", "日涨幅"])


@st.cache_data(ttl=3600, show_spinner=False)
def benchmark_history(start_date: str, end_date: str, code: str = "510300") -> pd.DataFrame:
    """业绩走势基准：默认沪深300ETF（510300），可指定其它 ETF。"""
    try:
        from sts.data.market import _fetch_history

        payload = _fetch_history(str(code or "510300").zfill(6), start_date, end_date, "qfq")
        if not payload.get("ok") or payload.get("data") is None:
            return pd.DataFrame(columns=["日期", "收盘"])
        frame = payload["data"].copy()
        frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
        frame["收盘"] = pd.to_numeric(frame["收盘"], errors="coerce")
        return frame.dropna(subset=["日期", "收盘"])[["日期", "收盘"]].sort_values("日期")
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["日期", "收盘"])


@st.cache_data(ttl=86400, show_spinner=False)
def fund_stock_holdings(code: str, year: Optional[str] = None) -> Dict[str, Any]:
    """基金最近披露的股票持仓（指数/股票/QDII 基金）。"""
    code = normalize_fund_code(code)
    if not code or not AKSHARE_AVAILABLE:
        return {"code": code, "rows": pd.DataFrame(columns=_STOCK_COLUMNS), "year": "", "error": "akshare 不可用"}
    years = [str(year)] if year else [str(date.today().year), str(date.today().year - 1)]
    errors = []
    for y in years:
        try:
            frame = ak.fund_portfolio_hold_em(symbol=code, date=y)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{y}: {exc}")
            continue
        if frame is None or frame.empty:
            continue
        rows = normalize_holding_frame(frame, "股票")
        if rows.empty:
            continue
        return {
            "code": code,
            "rows": rows,
            "year": y,
            "error": "",
            "quarter": latest_quarter(rows),
        }
    return {
        "code": code,
        "rows": pd.DataFrame(columns=_STOCK_COLUMNS),
        "year": "",
        "error": "；".join(errors[-2:]) if errors else "没有披露股票持仓",
    }


def latest_quarter(rows: pd.DataFrame) -> str:
    """按“年 + 季度”取最新披露季度，避免依赖接口返回顺序。"""
    if rows is None or rows.empty or "季度" not in rows.columns:
        return ""
    def _key(value: Any) -> tuple:
        text = str(value or "")
        year = re.search(r"(20\d{2})", text)
        q = re.search(r"([1-4])\s*季度", text)
        return (int(year.group(1)) if year else 0, int(q.group(1)) if q else 0)
    return max((str(v) for v in rows["季度"].dropna().unique()), key=_key)


def fund_bond_summary(rows: pd.DataFrame) -> Dict[str, Any]:
    if rows is None or rows.empty:
        return {"count": 0, "top10_weight": 0.0, "total_weight": 0.0, "quarter": ""}
    weights = pd.to_numeric(rows["占净值比例"], errors="coerce").fillna(0.0)
    return {
        "count": int(len(rows)),
        "top10_weight": round(float(weights.head(10).sum()), 2),
        "total_weight": round(float(weights.sum()), 2),
        "quarter": latest_quarter(rows),
    }


__all__ = [
    "FUND_TYPE", "normalize_fund_code", "fund_basic", "fund_nav",
    "fund_bond_holdings", "fund_bond_summary", "fund_stock_holdings", "latest_quarter",
    "normalize_holding_frame",
    "fund_nav_history", "benchmark_history",
]
