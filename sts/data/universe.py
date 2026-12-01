from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import List, Optional, Tuple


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

from sts.core.common import DataUnavailable
from sts.core.constants import STOCK_UNIVERSE_CACHE, STOCK_UNIVERSE_TTL
from sts.data.portfolio_store import _clean_stock_code, load_portfolio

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
