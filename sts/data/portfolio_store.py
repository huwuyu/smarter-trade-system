from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


# 行业字段取不到时（宽基 ETF、未填板块、东方财富被限流）统一标成「未分类」，
# 不要拿占位符「—」去算行业集中度——那会把「没有行业」误读成一个行业。
UNKNOWN_SECTOR = "未分类"
VALID_ASSET_TYPES = ("股票", "ETF/基金", "场外基金", "其他")
_ASSET_TYPE_ALIASES = {
    "股票": "股票", "a股": "股票", "stock": "股票",
    "etf": "ETF/基金", "etf/基金": "ETF/基金", "场内基金": "ETF/基金", "基金": "ETF/基金",
    "场外基金": "场外基金", "场外": "场外基金", "offfund": "场外基金",
    "其他": "其他", "other": "其他",
}


def _normalise_asset_type(value: Any) -> str:
    text = str(value or "").strip()
    return _ASSET_TYPE_ALIASES.get(text.lower(), "其他") if text else "股票"
_UNKNOWN_SECTOR_LABELS = {
    "", "—", "-", "--", "nan", "none", "null", "未分类", "未知", "其他", "其它",
}


def _normalise_sector(value: Any) -> str:
    text = str(value or "").strip()
    return UNKNOWN_SECTOR if text.lower() in _UNKNOWN_SECTOR_LABELS else text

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

from sts.core.common import _safe_float
from sts.core.constants import PORTFOLIO_COLUMNS, PORTFOLIO_CSV, PORTFOLIO_DIR, PORTFOLIO_META, TRADE_LOG_CSV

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
    out["资产类型"] = out["资产类型"].map(_normalise_asset_type)
    out["板块"] = out["板块"].map(_normalise_sector)
    out["备注"] = out["备注"].fillna("").astype(str).str.strip()

    for col in ("持仓数量", "可用数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例"):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype(float)
    out["可用数量"] = out["可用数量"].fillna(out["持仓数量"])
    out.loc[out["名称"] == "", "名称"] = out["代码"]
    explicit_watch = (
        out["自选"].astype(str).str.strip().str.lower()
        .isin(["true", "1", "是", "自选", "yes"])
    )
    # 自选是显式开关：清仓后是否保留由交易/详情页写入，不能因为数量为 0 强制置 True，
    # 否则详情页「移出自选」对 0 持仓的标的永远不生效。
    out["自选"] = explicit_watch
    # 0 持仓且不自选的行没有业务含义，读入时直接清理，避免下拉/统计残留。
    out = out[~((out["持仓数量"].fillna(0) <= 0) & (~out["自选"]))].copy()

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

_META_NUMERIC = (
    "total_assets", "market_value", "floating_pnl", "available_cash",
    "position_ratio", "other_assets", "day_pnl", "day_pnl_pct",
)


def normalize_meta(meta: Any) -> Dict[str, Any]:
    """把 portfolio_meta.json 的数值字段统一成 float/None，文本字段统一成 str。"""
    if not isinstance(meta, dict):
        return {}
    out = dict(meta)
    for key in _META_NUMERIC:
        if key not in out:
            continue
        value = _safe_float(out.get(key))
        out[key] = value
    for key in ("as_of", "source"):
        if key in out:
            out[key] = str(out.get(key) or "").strip()
    return out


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
    return normalize_portfolio(df), normalize_meta(meta)

def load_trade_log(path: Optional[Path] = None) -> pd.DataFrame:
    """读取本地成交记录；``path`` 便于测试/多账户隔离。"""
    columns = ["日期", "时间", "代码", "名称", "方向", "价格", "数量", "金额", "手续费", "实现盈亏", "备注"]
    target = Path(path) if path else TRADE_LOG_CSV
    if not target.exists():
        return pd.DataFrame(columns=columns)
    try:
        df = pd.read_csv(target, dtype={"代码": str})
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=columns)
    for col in columns:
        if col not in df.columns:
            df[col] = 0.0 if col in ("价格", "数量", "金额", "手续费", "实现盈亏") else ""
    # 只取日期部分再按固定格式解析，避免 mixed format 时后续行变 NaT
    date_text = df["日期"].astype(str).str.strip().str.slice(0, 10).str.replace("/", "-", regex=False)
    df["日期"] = pd.to_datetime(date_text, errors="coerce", format="%Y-%m-%d")
    for col in ["价格", "数量", "金额", "手续费", "实现盈亏"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    df["手续费"] = df["手续费"].fillna(0.0)
    df["代码"] = df["代码"].map(_clean_stock_code)
    df["名称"] = df["名称"].fillna("").astype(str).str.strip()
    df.loc[df["名称"] == "", "名称"] = df["代码"]
    side_map = {"买": "买入", "买入": "买入", "buy": "买入", "b": "买入",
                "卖": "卖出", "卖出": "卖出", "sell": "卖出", "s": "卖出"}
    df["方向"] = df["方向"].fillna("").astype(str).str.strip().str.lower().map(side_map).fillna("")
    time_text = df["时间"].fillna("").astype(str).str.strip()
    time_text = time_text.where(time_text.str.fullmatch(r"([01]\d|2[0-3]):[0-5]\d"), "")
    df["时间"] = time_text
    df["备注"] = df["备注"].fillna("").astype(str).str.strip()
    df = df[df["代码"] != ""]
    return df.dropna(subset=["日期"]).reset_index(drop=True)

def save_portfolio(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    PORTFOLIO_DIR.mkdir(parents=True, exist_ok=True)
    normalize_portfolio(df).to_csv(PORTFOLIO_CSV, index=False, encoding="utf-8")
    PORTFOLIO_META.write_text(
        json.dumps(normalize_meta(meta), ensure_ascii=False, indent=2), encoding="utf-8"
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

    sector_table = df.assign(_w=df["市值"].fillna(0))
    sector_table["板块"] = sector_table["板块"].map(_normalise_sector)
    sector = (
        sector_table.groupby("板块")["_w"].sum()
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
